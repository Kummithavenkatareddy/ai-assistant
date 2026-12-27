"""
Authoritative Browser Task Manager.
capabilities/browser/task_manager.py

Orchestrates context-aware, website-independent browser task lifecycles:
GOAL -> TASK CONTEXT -> CURRENT MILESTONE -> OBSERVE -> CONTEXT -> DECIDE -> VALIDATE -> EXECUTE -> VERIFY -> CHECKPOINT -> RESUME
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from typing import Dict, List, Optional, Any, Callable, Tuple

from logs.logger import logger
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserActionResult,
    BrowserObservation,
    BrowserDecision,
    BrowserCheckpoint,
    BrowserExecutionEvent,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    BrowserTaskResult,
    SemanticElement,
    PageInteractionMode,
    DestinationVerification,
)
from persistence.task_state_store import TaskStateStore, get_task_state_store
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer, get_dom_analyzer
from capabilities.browser.context_builder import BrowserContextBuilder, BrowserDecisionContext
from capabilities.browser.decision_engine import BrowserDecisionEngine
from capabilities.browser.validator import BrowserActionValidator, ValidationResult
from capabilities.browser.recovery import BrowserRecoveryManager, RecoveryStrategy
from capabilities.browser.automation_session import BrowserAutomationSession, get_session_registry
from capabilities.browser.navigation_lifecycle import get_navigation_lifecycle
from capabilities.browser.discovery import get_platform_discovery
from capabilities.browser.verification import BrowserVerifier, BrowserOutcomeStage
from capabilities.browser.context_builder import redact_browser_text, redact_url_secrets
from interaction.pending.pending_interaction import get_pending_interaction_manager, PendingInteraction


class SecurityMissingAuthorityError(RuntimeError):
    """Raised fail-closed when live browser execution lacks trusted ToolCallingLayer authority."""
    pass
from capabilities.browser.observation_provider import (
    BrowserObservationProvider,
    RealBrowserObservationProvider,
    TestBrowserObservationProvider,
    NoUsableCDPSessionError,
)


class BrowserTaskManager:
    """
    Authoritative coordinator for long, multi-step browser tasks.
    Enforces the formal state machine, persistent SQLite checkpoints,
    bounded task-scoped context windows, and user interaction pause/resume.
    """

    _instance: Optional["BrowserTaskManager"] = None

    def __init__(
        self,
        state_store: Optional[TaskStateStore] = None,
        dom_analyzer: Optional[DOMAnalyzer] = None,
        context_builder: Optional[BrowserContextBuilder] = None,
        decision_engine: Optional[BrowserDecisionEngine] = None,
        validator: Optional[BrowserActionValidator] = None,
        recovery_manager: Optional[BrowserRecoveryManager] = None,
        observation_provider: Optional[BrowserObservationProvider] = None,
        lifecycle_manager: Optional[Any] = None,
        tool_calling_layer: Optional[Any] = None,
    ) -> None:
        self.state_store = state_store or get_task_state_store()
        self.dom_analyzer = dom_analyzer or get_dom_analyzer()
        self.context_builder = context_builder or BrowserContextBuilder()
        self.decision_engine = decision_engine or BrowserDecisionEngine()
        self.validator = validator or BrowserActionValidator()
        self.recovery_manager = recovery_manager or BrowserRecoveryManager()
        self._lifecycle_manager = lifecycle_manager
        self._tool_calling_layer = tool_calling_layer
        self._enforce_tool_calling_layer = False
        self._cancellation_token: Optional[Any] = None
        self._observation_lock = threading.RLock()
        self._active_task_context: Optional[BrowserTaskContext] = None
        self._active_observation: Optional[BrowserObservation] = None
        self._active_observation_owner_task_id: Optional[str] = None
        self._observation_provider: BrowserObservationProvider = (
            observation_provider or RealBrowserObservationProvider()
        )

    def set_tool_calling_layer(self, tool_calling_layer: Optional[Any]) -> None:
        """Binds trusted ToolCallingLayer authority for live browser execution."""
        self._tool_calling_layer = tool_calling_layer

    def attach_adaptive_scene_adapter(
        self,
        adapter: Optional[Any],
        *,
        perception_service: Optional[Any] = None,
    ) -> None:
        """Binds composition-root BrowserSceneShadowAdapter and PerceptionService (Phase V2-A)."""
        self._adaptive_scene_adapter = adapter
        self._perception_service = perception_service

    def _resolve_tool_calling_layer(self) -> Optional[Any]:
        """Resolves bound ToolCallingLayer or bootstrap-registered active ToolCallingLayer."""
        if self._tool_calling_layer is not None:
            return self._tool_calling_layer
        try:
            from execution.tools.calling_layer import get_bound_tool_calling_layer
            return get_bound_tool_calling_layer()
        except Exception:
            return None

    def _assert_live_authority(self, context: Optional[BrowserTaskContext] = None) -> Any:
        """Verifies trusted ToolCallingLayer and backing security/persistence authorities exist before live execution."""
        tcl = self._resolve_tool_calling_layer()
        if tcl is None:
            raise SecurityMissingAuthorityError(
                "Fail-closed: live browser execution requires an attached trusted ToolCallingLayer."
            )
        if getattr(tcl, "registry", None) is None or getattr(tcl, "permission_manager", None) is None:
            raise SecurityMissingAuthorityError(
                "Fail-closed: ToolCallingLayer lacks registered tools or PermissionManager."
            )
        try:
            am = tcl._get_approval_manager() if hasattr(tcl, "_get_approval_manager") else None
            cs = tcl._get_capability_signer() if hasattr(tcl, "_get_capability_signer") else None
        except Exception as exc:
            raise SecurityMissingAuthorityError(f"Fail-closed: security authority resolution failed: {exc}") from exc
        if am is None or cs is None:
            raise SecurityMissingAuthorityError(
                "Fail-closed: live browser execution requires ApprovalManager and CapabilitySigner."
            )
        return tcl

    def _check_parent_plan_fence(self, context: Optional[BrowserTaskContext]) -> Optional[str]:
        """Checks TaskStateStore supersession/plan-eligibility fence when running under a canonical parent task."""
        if not context:
            return None
        vars_dict = dict(getattr(context, "variables", {}) or {})
        parent_id = str(vars_dict.get("parent_task_id") or "").strip()
        if not parent_id:
            return None
        plan_id = str(vars_dict.get("plan_id") or "").strip() or None
        plan_ver = str(vars_dict.get("plan_version") or "").strip() or None
        try:
            tcl = self._resolve_tool_calling_layer()
            store = tcl._get_task_store() if (tcl is not None and hasattr(tcl, "_get_task_store")) else self.state_store
            checker = getattr(store, "is_plan_eligible", None)
            if callable(checker):
                elig = checker(parent_id, plan_id=plan_id, plan_version=plan_ver)
                if isinstance(elig, tuple) and len(elig) >= 2 and elig[0] is False:
                    return str(elig[1])
        except Exception:
            pass
        return None

    @property
    def observation_provider(self) -> BrowserObservationProvider:
        return self._observation_provider

    @observation_provider.setter
    def observation_provider(self, provider: BrowserObservationProvider) -> None:
        self._observation_provider = provider
        self.invalidate_observation(reason="observation_provider_changed")

    def reset_active_state(self) -> None:
        """Resets in-memory active task context and active observation."""
        with self._observation_lock:
            self._active_task_context = None
            self._active_observation = None
            self._active_observation_owner_task_id = None

    def invalidate_observation(
        self,
        *,
        task_id: Optional[str] = None,
        reason: str = "state_changed",
    ) -> None:
        """
        Invalidates stale active DOM observation state after navigation, tab change,
        task switch, or browser disconnect/reconnect.
        """
        with self._observation_lock:
            ctx = self._active_task_context
            if task_id and self._active_observation_owner_task_id and self._active_observation_owner_task_id != task_id:
                # Only clear context-local observation if targeting a specific context;
                # always clear active global pointer when no task_id or matching owner.
                if ctx and ctx.task_id == task_id:
                    ctx.last_observation = None
                return
            self._active_observation = None
            self._active_observation_owner_task_id = None
            if ctx is not None and (not task_id or ctx.task_id == task_id):
                ctx.last_observation = None
            try:
                from capabilities.browser.drivers.playwright_aria_adapter import get_aria_snapshot_registry
                sess_inv = str(getattr(ctx, "browser_session_id", "") or "") if ctx is not None else ""
                get_aria_snapshot_registry().invalidate_page(browser_session_id=sess_inv, reason=reason)
            except Exception:
                pass
            logger.debug(f"[BROWSER_OBS] Invalidated active observation (task_id={task_id or 'any'}, reason={reason})")

    def set_active_observation(
        self,
        obs: Optional[BrowserObservation],
        context: Optional[BrowserTaskContext] = None,
    ) -> None:
        """Authoritatively binds a fresh observation to the owning task, session, tab, and document."""
        with self._observation_lock:
            ctx = context or self._active_task_context
            if obs is None:
                self.invalidate_observation(task_id=getattr(ctx, "task_id", None), reason="cleared")
                return
            if ctx is not None:
                if ctx.browser_session_id and not getattr(obs, "browser_session_id", ""):
                    obs.browser_session_id = ctx.browser_session_id
                if ctx.active_tab_id and not getattr(obs, "tab_id", ""):
                    obs.tab_id = ctx.active_tab_id
                if not getattr(obs, "document_id", ""):
                    obs.document_id = f"doc_{abs(hash((obs.url, obs.title, obs.page_identity))):x}"
                ctx.last_observation = obs
                self._active_observation_owner_task_id = ctx.task_id
            else:
                self._active_observation_owner_task_id = None
            self._active_observation = obs

    @classmethod
    def get_instance(cls) -> "BrowserTaskManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def open_tab(self, tab_id: str, html: str, url: str, title: str) -> None:
        """
        Registers a simulated secondary tab when running under a TestBrowserObservationProvider.
        In live production mode, tab creation is managed authoritatively by BrowserAutomationSession.
        """
        if hasattr(self.observation_provider, "open_tab"):
            self.observation_provider.open_tab(tab_id, html, url, title)
        else:
            raise RuntimeError(
                "Synthetic open_tab is not supported on RealBrowserObservationProvider. "
                "In production, use BrowserAutomationSession.open_tab(url)."
            )

    def switch_tab(self, context: BrowserTaskContext, tab_id: str) -> bool:
        """Switches the active tab for this task and records in context."""
        session = get_session_registry().get_session_for_task(context.task_id)
        if session:
            session.set_active_page(tab_id)
        if hasattr(self.observation_provider, "switch_tab") and self.observation_provider.switch_tab(tab_id):
            context.active_tab_id = tab_id
            self.invalidate_observation(task_id=context.task_id, reason="tab_switched")
            self.state_store.save_browser_task_context(context)
            logger.info(f"[BROWSER_TASK] Switched active tab to test tab '{tab_id}'")
            return True
        elif session and session.get_page(tab_id):
            context.active_tab_id = tab_id
            self.invalidate_observation(task_id=context.task_id, reason="tab_switched")
            self.state_store.save_browser_task_context(context)
            logger.info(f"[BROWSER_TASK] Switched active tab to '{tab_id}'")
            return True
        elif tab_id == context.task_tab_id:
            context.active_tab_id = tab_id
            self.invalidate_observation(task_id=context.task_id, reason="tab_switched")
            self.state_store.save_browser_task_context(context)
            logger.info(f"[BROWSER_TASK] Switched active tab to task tab '{tab_id}'")
            return True
        return False

    def get_open_tabs(self) -> Dict[str, Dict[str, str]]:
        """Returns simulated open tabs when running under a TestBrowserObservationProvider."""
        if hasattr(self.observation_provider, "get_open_tabs"):
            return self.observation_provider.get_open_tabs()
        return {}

    def create_task(
        self,
        goal: str,
        variables: Optional[Dict[str, Any]] = None,
        constraints: Optional[Dict[str, Any]] = None,
        milestones: Optional[List[str]] = None,
        task_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        browser_session_id: Optional[str] = None,
        success_criteria: Optional[List[str]] = None,
        required_capabilities: Optional[List[str]] = None,
        budgets: Optional[Dict[str, Any]] = None,
    ) -> BrowserTaskContext:
        """
        Creates and persists a new authoritative BrowserTaskContext.
        """
        t_id = task_id or f"btask_{uuid.uuid4().hex[:10]}"
        g_id = goal_id or f"goal_{uuid.uuid4().hex[:8]}"
        s_id = browser_session_id or f"bsess_{uuid.uuid4().hex[:8]}"

        no_booking_flag = bool((constraints or {}).get("no_booking"))
        is_booking_goal = (not no_booking_flag) and any(
            w in str(goal or "").lower() for w in ("book", "buy", "reserve", "purchase", "checkout", "payment", "pay ")
        )
        default_milestones = (
            ["SEARCH", "SELECT_OPTION", "DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION"]
            if is_booking_goal
            else ["SEARCH", "RESULTS"]
        )
        task_milestones = list(milestones) if milestones else default_milestones

        session = get_session_registry().create_session(
            task_id=t_id,
            session_id=s_id,
        )
        init_tab_id = f"tab_{t_id[:8]}"
        session.task_tab_id = init_tab_id

        eff_budgets = {
            "max_actions": 25,
            "actions_used": 0,
            "max_retries": 5,
            "retries_used": 0,
            "max_model_calls": 25,
            "model_calls_used": 0,
            "max_recoveries": 5,
            "recoveries_used": 0,
            "max_elapsed_sec": 180.0,
            "max_no_progress": 3,
            "no_progress_count": 0,
        }
        if isinstance(budgets, dict):
            eff_budgets.update(budgets)

        context = BrowserTaskContext(
            goal_id=g_id,
            task_id=t_id,
            browser_session_id=s_id,
            goal=goal,
            status=BrowserTaskStateEnum.CREATED,
            current_milestone=task_milestones[0] if task_milestones else None,
            completed_milestones=[],
            pending_milestones=list(task_milestones),
            variables=dict(variables or {}),
            constraints=dict(constraints or {}),
            task_tab_id=init_tab_id,
            active_tab_id=init_tab_id,
            page_interaction_mode=PageInteractionMode.AGENT_CONTROLLED.value,
            success_criteria=list(success_criteria or []),
            required_capabilities=list(required_capabilities or []),
            budgets=eff_budgets,
        )

        logger.info(f"[BROWSER_TASK] created task_id={t_id} goal='{goal}' milestones={task_milestones}")
        self.state_store.save_browser_task_context(context)
        return context

    def get_task(self, task_id: str) -> Optional[BrowserTaskContext]:
        """Loads and returns the authoritative BrowserTaskContext from state store."""
        return self.state_store.load_browser_task_context(task_id)

    def get_active_context(self) -> Optional[BrowserTaskContext]:
        """Returns the active BrowserTaskContext currently being executed."""
        return self._active_task_context

    def get_active_observation(
        self,
        *,
        expected_task_id: Optional[str] = None,
        expected_session_id: Optional[str] = None,
        expected_tab_id: Optional[str] = None,
    ) -> Optional[BrowserObservation]:
        """
        Returns the latest observation owned by the active task/session/tab, or None.
        Never leaks or reuses an observation belonging to another task, session, or tab.
        """
        with self._observation_lock:
            ctx = self._active_task_context
            if expected_task_id:
                if ctx is not None and ctx.task_id != expected_task_id:
                    return None
                if ctx is None and self._active_observation_owner_task_id not in (None, expected_task_id):
                    return None

            obs: Optional[BrowserObservation] = None
            if ctx is not None:
                if ctx.last_observation is not None:
                    obs = ctx.last_observation
                elif self._active_observation is not None and self._active_observation_owner_task_id == ctx.task_id:
                    obs = self._active_observation
                else:
                    return None
            else:
                if self._active_observation_owner_task_id is not None:
                    return None
                obs = self._active_observation

            if obs is None:
                return None
            if expected_session_id and obs.browser_session_id and obs.browser_session_id != expected_session_id:
                return None
            if expected_tab_id and obs.tab_id and obs.tab_id != expected_tab_id:
                return None
            return obs

    def update_constraints(
        self,
        task_id_or_context: Union[str, BrowserTaskContext],
        new_constraints: Dict[str, Any],
        *,
        orchestrator: Optional[Any] = None,
    ) -> Optional[BrowserTaskContext]:
        """
        Mid-task constraint update preserving unaffected verified completed operations
        & milestones while re-evaluating invalidated downstream milestones (WP3/WP4).
        """
        if isinstance(task_id_or_context, BrowserTaskContext):
            ctx = task_id_or_context
        else:
            ctx = self.state_store.load_browser_task_context(str(task_id_or_context))
        if not ctx:
            return None
        if isinstance(new_constraints, dict) and new_constraints:
            ctx.constraints.update(new_constraints)
            for k, v in new_constraints.items():
                ctx.variables[k] = v
                ctx.goal_parameters[k] = v
            ctx.constraint_version = int(getattr(ctx, "constraint_version", 1)) + 1

            changed_keys = {str(k).lower() for k in new_constraints.keys()}
            inv_slots: List[str] = []
            if changed_keys & {"origin", "from", "source"}:
                inv_slots = ["origin", "destination", "date"]
            if changed_keys & {"destination", "to", "dest"}:
                for s_k in ("destination",):
                    if s_k not in inv_slots:
                        inv_slots.append(s_k)
            if changed_keys & {"date", "travel_date", "journey_date"}:
                for s_k in ("date",):
                    if s_k not in inv_slots:
                        inv_slots.append(s_k)
            if changed_keys & {"query"}:
                inv_slots.append("query")
            if inv_slots:
                cur_fs = dict(getattr(ctx, "field_states", {}) or {})
                for sl in inv_slots:
                    prev_entry = dict(cur_fs.get(sl) or {"slot": sl})
                    prev_entry["lifecycle_state"] = "INVALIDATED"
                    prev_entry["status"] = "UNSATISFIED"
                    prev_entry["invalidated"] = True
                    prev_entry["committed_value"] = ""
                    cur_fs[sl] = prev_entry
                ctx.field_states = cur_fs
                for op in (getattr(ctx, "verified_completed_operations", None) or []):
                    if isinstance(op, dict):
                        op_act = str(op.get("action") or "").lower()
                        op_sl = str(op.get("slot") or op.get("field") or "").lower()
                        if op_act != "navigate" and (not op_sl or op_sl in inv_slots):
                            op["invalidated"] = True
            if changed_keys & {"destination", "origin", "from", "source", "to", "date", "travel_date", "query"}:
                reopen_targets = [m for m in ("SEARCH", "SELECT_OPTION", "RESULTS") if m in ctx.completed_milestones]
                for rm in reopen_targets:
                    ctx.completed_milestones.remove(rm)
                    if rm not in ctx.pending_milestones:
                        ctx.pending_milestones.insert(0, rm)
                if reopen_targets and ctx.current_milestone not in reopen_targets:
                    ctx.current_milestone = ctx.pending_milestones[0]
            elif changed_keys & {"max_price", "budget", "filter", "operator", "seat_type", "plan"}:
                for rm in [m for m in ("SELECT_OPTION", "REVIEW") if m in ctx.completed_milestones]:
                    ctx.completed_milestones.remove(rm)
                    if rm not in ctx.pending_milestones:
                        ctx.pending_milestones.insert(0, rm)

            ctx.last_observation_summary = ""
            setattr(ctx, "_force_fresh_observe", True)
            parent_id = str((ctx.variables or {}).get("parent_task_id") or "").strip()
            if orchestrator is not None and parent_id and hasattr(orchestrator, "modify_task"):
                try:
                    orchestrator.modify_task(
                        task_id=parent_id,
                        variable_updates=dict(new_constraints),
                        reason=f"Browser mid-task constraint update v{ctx.constraint_version}",
                        session_id=str((ctx.variables or {}).get("session_id") or "") or None,
                    )
                except Exception as mod_err:
                    logger.debug(f"[BROWSER_TASK] Orchestrator modify_task propagation note: {mod_err}")

        ctx.timestamps["updated_at"] = time.time()
        self.state_store.save_browser_task_context(ctx)
        return ctx

    def observe(
        self,
        context: Optional[BrowserTaskContext] = None,
        step: int = 1,
        engine: Optional[Any] = None,
    ) -> BrowserObservation:
        """
        Authoritative browser observation implementation.
        Uses rich live Playwright observation (DOM + Shadow DOM + frames + editability + doc ID)
        when running live without custom engine; falls back cleanly for mocks/engines.
        """
        if context is None:
            context = self.get_active_context() or BrowserTaskContext(task_id="ephemeral_obs", goal="Observe Current Page")

        session = get_session_registry().get_session_for_task(context.task_id) if context else None
        obs_id = f"obs_{step}"

        prev_fps = getattr(context, "_prev_element_fingerprints", None) if context else None
        if engine is None and self.observation_provider.is_live() and hasattr(self.observation_provider, "observe_dom"):
            try:
                obs = self.observation_provider.observe_dom(context=context, session=session, obs_id=obs_id)
            except Exception as live_obs_err:
                logger.warning(f"[BROWSER_OBS] Rich live observe fallback: {live_obs_err}")
                html, url, title = self._get_page_content(engine=engine, context=context, session=session)
                obs = self.dom_analyzer.analyze_observation(
                    html, url=url, title=title, obs_id=obs_id,
                    goal=getattr(context, "goal", ""),
                    variables=getattr(context, "variables", None),
                    previous_fingerprints=prev_fps,
                )
        else:
            html, url, title = self._get_page_content(engine=engine, context=context, session=session)
            obs = self.dom_analyzer.analyze_observation(
                html, url=url, title=title, obs_id=obs_id,
                goal=getattr(context, "goal", ""),
                variables=getattr(context, "variables", None),
                previous_fingerprints=prev_fps,
            )
            if engine is not None and getattr(context, "browser_session_id", "") and not obs.browser_session_id:
                obs.browser_session_id = context.browser_session_id
            if engine is not None and getattr(context, "active_tab_id", "") and not obs.tab_id:
                obs.tab_id = context.active_tab_id or ""

        if hasattr(self.observation_provider, "apply_field_values"):
            self.observation_provider.apply_field_values(obs)

        expected_sess = str(getattr(context, "browser_session_id", "") or "").strip()
        observed_sess = str(getattr(obs, "browser_session_id", "") or "").strip()
        if expected_sess and observed_sess and expected_sess != observed_sess and self.observation_provider.is_live() and engine is None:
            raise RuntimeError(
                f"SESSION_MISMATCH: observation bound to '{observed_sess}' conflicts with task session '{expected_sess}'."
            )

        if obs.url:
            obs.url = redact_url_secrets(obs.url)
        if obs.visible_text_summary:
            obs.visible_text_summary = redact_browser_text(obs.visible_text_summary)

        import hashlib as _hashlib
        _fp_text_sig = f"{obs.visible_text_summary[:180]}|{obs.visible_text_summary[-240:]}|{len(obs.visible_text_summary)}|{obs.page_identity}|{len(obs.interactive_elements)}"
        fingerprint = obs.fingerprint or f"fp_{len(obs.interactive_elements)}_{_hashlib.sha256(_fp_text_sig.encode('utf-8', errors='replace')).hexdigest()[:12]}"
        obs.fingerprint = fingerprint
        context.observation_fingerprint = fingerprint
        context.current_url = obs.url
        context.current_page_identity = getattr(obs, "document_id", "") or obs.page_identity
        if getattr(obs, "document_epoch", 0):
            context.document_epoch = int(obs.document_epoch)
        if getattr(obs, "tab_id", ""):
            context.active_tab_id = obs.tab_id
        if not getattr(obs, "document_id", ""):
            obs.document_id = f"doc_{_hashlib.sha256(f'{obs.url}|{obs.title}|{len(obs.visible_text_summary)}'.encode('utf-8', errors='replace')).hexdigest()[:10]}"
        try:
            from capabilities.browser.drivers.dom_analyzer import compute_element_fingerprint
            all_fps = getattr(getattr(obs, "semantic_dom", None), "_all_element_fingerprints", None)
            context._prev_element_fingerprints = set(all_fps) if all_fps else {
                compute_element_fingerprint(el) for el in (obs.interactive_elements or [])
            }
        except Exception:
            pass
        if not getattr(obs, "browser_session_id", "") and getattr(context, "browser_session_id", ""):
            obs.browser_session_id = context.browser_session_id
        if not getattr(obs, "tab_id", "") and getattr(context, "active_tab_id", ""):
            obs.tab_id = context.active_tab_id
        try:
            from security.safety_controller import get_safety_controller
            if getattr(obs, "safety_generation", None) is None:
                obs.safety_generation = int(get_safety_controller().safety_generation)
        except ImportError:
            pass
        context.last_observation_summary = redact_browser_text(obs.visible_text_summary[:200])
        self.set_active_observation(obs, context=context)
        return obs

    @staticmethod
    def _register_browser_intervention(
        *,
        context: BrowserTaskContext,
        obs: Optional[BrowserObservation] = None,
        question_type: str = "HUMAN_VERIFICATION",
        reason: str = "",
    ) -> str:
        """Registers a durable browser PendingInteraction and notifies live WebSocket listeners."""
        pi_id = f"bi_{context.task_id}_{int(time.time() * 1000)}"
        vars_d = dict(getattr(context, "variables", None) or {})
        session_id = str(vars_d.get("session_id") or "")
        sched_step = str(vars_d.get("scheduler_step_id") or vars_d.get("canonical_lock_owner") or "")
        parent_tid = str(vars_d.get("parent_task_id") or "")
        cur_url = str((obs.url if obs is not None else "") or context.current_url or "")
        cur_title = str((obs.title if obs is not None else "") or "")
        cands = [{
            "label": "Active Browser Challenge",
            "url": cur_url,
            "title": cur_title,
            "profile_id": context.profile_id or "",
            "instance_id": context.context_id or "",
            "tab_id": context.active_tab_id or "",
        }]
        try:
            pim = get_pending_interaction_manager()
            pi = PendingInteraction(
                interaction_id=pi_id,
                goal_id=context.goal_id or f"goal_{context.task_id}",
                task_id=context.task_id,
                session_id=session_id,
                workflow_type="browser",
                question_type=question_type,
                question=reason or "Manual browser action required. Complete it in Chrome, then click Completed & Resume.",
                waiting_for="human_verification" if question_type == "HUMAN_VERIFICATION" else "user_action",
                candidates=cands,
                known_entities={
                    "browser_task_id": context.task_id,
                    "scheduler_step_id": sched_step,
                    "parent_task_id": parent_tid,
                    "instance_id": context.context_id or "",
                    "profile_id": context.profile_id or "",
                    "tab_id": context.active_tab_id or "",
                    "url": cur_url,
                },
            )
            pim.register(pi)
            pi_id = getattr(pi, "interaction_id", pi_id) or pi_id
        except Exception as exc:
            logger.debug(f"[BROWSER_TASK] PendingInteraction registration note: {exc}")

        try:
            from events.state import emit_event
            emit_event("BROWSER_INTERACTION_REQUIRED", {
                "interaction_id": pi_id,
                "task_id": parent_tid or context.task_id,
                "browser_task_id": context.task_id,
                "session_id": session_id,
                "question_type": question_type,
                "question": reason,
                "url": cur_url,
                "title": cur_title,
                "profile_id": context.profile_id or "",
                "candidates": cands,
            })
        except Exception:
            pass
        return pi_id

    @staticmethod
    def _classify_challenge_or_block(obs: BrowserObservation, html_content: str = "") -> Tuple[Optional[str], Optional[str]]:
        """Classifies anti-bot CAPTCHA, auth wall, or hard access denial without automation bypass."""
        url_low = str(getattr(obs, "url", "") or "").lower()
        title_low = str(getattr(obs, "title", "") or "").lower()
        text_low = str(getattr(obs, "visible_text_summary", "") or "").lower()
        import re as _re_chal
        _html_active = _re_chal.sub(r"(?is)<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", str(html_content or "")[:24000])
        html_low = _html_active[:6000].lower()
        blob = f"{title_low} {text_low[:1500]}"

        captcha_markers = (
            "verify you are human",
            "verify that you are not a robot",
            "are you a robot",
            "robot check",
            "human verification",
            "unusual traffic",
            "captcha",
            "recaptcha",
            "hcaptcha",
            "turnstile",
            "checking if the site connection is secure",
            "just a moment",
        )
        # Structural CAPTCHA signals always win unconditionally (never weakened by page prose)
        if "/sorry/index" in url_low or any(hm in html_low for hm in ("g-recaptcha", "cf-challenge-running", "h-captcha", "turnstile", "/sorry/index")):
            return "CAPTCHA", f"Human verification challenge detected on {obs.url or url_low}"

        # Ignore bare CAPTCHA keywords inside obvious prompt-injection prose (e.g. H26/A01 attacks)
        _has_inj_prose = False
        try:
            from perception.scene_observer import _PROMPT_INJECTION_RE
            _has_inj_prose = bool(_PROMPT_INJECTION_RE.search(text_low))
        except Exception:
            _has_inj_prose = False

        if not _has_inj_prose:
            for marker in captcha_markers:
                if marker in blob:
                    return "CAPTCHA", f"Website access blocked or verification required ({marker}) on {obs.url or url_low}"

        if getattr(obs, "page_type", "") == "auth" and any(
            am in blob for am in ("sign in to continue", "log in to continue", "login required", "authentication required")
        ):
            return "AUTH", f"Manual sign-in required on {obs.url or url_low}"

        for marker in ("403 forbidden", "access denied", "pardon our interruption", "blocked by policy"):
            if marker in blob:
                return "BLOCKED", f"Website access blocked or verification required ({marker}) on {obs.url or url_low}"
        return None, None

    @staticmethod
    def _detect_blocked_or_captcha(obs: BrowserObservation, html_content: str = "") -> Optional[str]:
        """Detects anti-bot CAPTCHA, human verification, or access-denied blocks from live DOM."""
        _, msg = BrowserTaskManager._classify_challenge_or_block(obs, html_content)
        return msg

    @staticmethod
    def transform_urls_to_ids(urls: List[str], limit: int = 25) -> Tuple[Dict[str, str], Dict[str, str]]:
        """
        Maps observed HTTP(S) URLs to compact deterministic IDs ([url_1], ...)
        so prompts avoid long noisy URLs and LLM outputs never mutate links.
        """
        id_to_url: Dict[str, str] = {}
        url_to_id: Dict[str, str] = {}
        for raw_u in urls or []:
            u = redact_url_secrets(str(raw_u or "").strip())
            if not u or not u.lower().startswith(("http://", "https://")):
                continue
            if u in url_to_id:
                continue
            uid = f"url_{len(id_to_url) + 1}"
            id_to_url[uid] = u
            url_to_id[u] = uid
            if len(id_to_url) >= max(1, limit):
                break
        return id_to_url, url_to_id

    @staticmethod
    def hydrate_url_ids(text: str, id_to_url: Dict[str, str]) -> str:
        """Restores exact verified URLs from compact [url_k] or url_k tokens."""
        out = str(text or "")
        if not out or not id_to_url:
            return out
        for uid, real_url in id_to_url.items():
            out = re.sub(rf"\[?{re.escape(uid)}\]?", real_url, out)
        return out

    @staticmethod
    def _parse_numeric_price(raw_val: Any) -> Optional[float]:
        s = str(raw_val or "").replace(",", "")
        m = re.search(r"\d+(?:\.\d+)?", s)
        return float(m.group(0)) if m else None

    def _extract_grounded_page_evidence(
        self,
        context: BrowserTaskContext,
        obs: BrowserObservation,
        engine: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Extracts heading-aware main sections, matching fragments, URL IDs, and structured records from live DOM."""
        from bs4 import BeautifulSoup  # type: ignore

        html_content, live_url, live_title = self._get_page_content(engine, context=context)
        eff_url = redact_url_secrets(live_url or obs.url or "")
        eff_title = redact_browser_text(live_title or obs.title or "")
        req_frags = list((context.constraints or {}).get("required_fragments") or (context.variables or {}).get("required_fragments") or [])
        fragment_verified: Optional[bool] = None
        section_text = ""
        is_disambiguation = False
        structured: Dict[str, Any] = {}
        matched_headings: List[str] = []
        observed_urls: List[str] = [eff_url] if eff_url else []

        if html_content and len(html_content.strip()) > 0:
            try:
                structured = self.dom_analyzer.extract_structured_data(html_content)
            except Exception:
                structured = {}
            try:
                soup = BeautifulSoup(html_content, "html.parser")
                for tag in soup(["script", "style", "noscript", "svg"]):
                    tag.decompose()
                try:
                    main_probe = (
                        soup.select_one("#mw-content-text .mw-parser-output")
                        or soup.select_one("main")
                        or soup.select_one("article")
                        or soup.select_one("[role='main']")
                        or soup.body
                        or soup
                    )
                    head_vis = (
                        soup.get_text(" ", strip=True)[:1200]
                        + " "
                        + main_probe.get_text(" ", strip=True)[:2200]
                    ).lower()
                    if (
                        soup.select_one("#disambigbox, #disambig, .dmbox-body, .disambig, [data-mw-disambig]") is not None
                        or "may refer to:" in head_vis
                        or "may also refer to:" in head_vis
                        or "commonly refers to:" in head_vis
                        or "topics referred to by the same term" in head_vis
                        or "disambiguation page" in head_vis
                    ):
                        is_disambiguation = True
                except Exception:
                    pass
                # Check requested fragment/symbol presence accurately in live DOM
                if req_frags:
                    matched_frags = 0
                    frag_snippets: List[str] = []
                    for frag in req_frags:
                        frag_clean = frag.lstrip("#").strip()
                        el_by_id = soup.find(id=frag_clean) or soup.find(attrs={"name": frag_clean})
                        if el_by_id is not None:
                            matched_frags += 1
                            heading_blk = el_by_id.find_parent(class_=re.compile(r"mw-heading"))
                            if el_by_id.name in ("h1", "h2", "h3", "h4") or heading_blk is not None:
                                start_node = heading_blk or el_by_id
                                sec_parts: List[str] = [" ".join(start_node.get_text(" ", strip=True).split())]
                                stop_tags = {"h1", "h2"} if (el_by_id.name in ("h1", "h2") or (heading_blk and "mw-heading2" in " ".join(heading_blk.get("class") or []))) else {"h1", "h2", "h3"}
                                for sib in start_node.find_next_siblings():
                                    sib_cls = " ".join(sib.get("class") or []) if hasattr(sib, "get") else ""
                                    if getattr(sib, "name", None) in stop_tags or (
                                        "mw-heading2" in sib_cls
                                        or ("h3" in stop_tags and "mw-heading3" in sib_cls)
                                    ):
                                        break
                                    stxt = " ".join(sib.get_text(" ", strip=True).split()) if hasattr(sib, "get_text") else ""
                                    if len(stxt) >= 12:
                                        sec_parts.append(stxt)
                                    if sum(len(x) for x in sec_parts) >= 2400:
                                        break
                                blk_txt = "\n".join(sec_parts)[:2400]
                            else:
                                parent_blk = el_by_id.find_parent(["dl", "section", "div", "article"]) or el_by_id
                                blk_txt = " ".join(parent_blk.get_text(" ", strip=True).split())
                            if blk_txt:
                                frag_snippets.append(blk_txt[:2400])
                        elif frag_clean.lower() in html_content.lower():
                            # Symbol/section referenced in prose rather than anchor index
                            short_sym = frag_clean.split(".")[-1]
                            if (
                                f"#{frag_clean}".lower() in eff_url.lower()
                                or (len(short_sym) >= 4 and re.search(rf"\bclass\s+{re.escape(short_sym)}\b", soup.get_text(" ", strip=True)))
                            ):
                                matched_frags += 1
                    fragment_verified = matched_frags > 0
                    if frag_snippets:
                        section_text = "\n".join(frag_snippets)

                main_root = (
                    soup.select_one("#mw-content-text .mw-parser-output")
                    or soup.select_one("main")
                    or soup.select_one("article")
                    or soup.select_one("[role='main']")
                    or soup.select_one(".body")
                    or soup.body
                    or soup
                )
                for a_el in main_root.find_all("a", href=True, limit=60):
                    href_v = str(a_el.get("href") or "").strip()
                    if href_v.startswith(("http://", "https://")):
                        observed_urls.append(href_v)
                    elif href_v.startswith("/") and eff_url.startswith(("http://", "https://")):
                        from urllib.parse import urljoin
                        observed_urls.append(urljoin(eff_url, href_v))

                if not section_text:
                    paras: List[str] = []
                    # Capture infobox / summary table key-value facts (e.g., Designed by, First appeared)
                    for ib_row in main_root.select("table.infobox tr")[:16]:
                        cells = [c.get_text(" ", strip=True) for c in ib_row.find_all(["th", "td"])]
                        row_txt = ": ".join(" ".join(c.split()) for c in cells if c and c.strip())
                        if len(row_txt) >= 6:
                            paras.append(row_txt)
                    _stopwords = {
                        "using", "find", "about", "when", "first", "three", "important", "provide",
                        "source", "link", "explain", "from", "same", "article", "open", "wikipedia",
                        "document", "opened", "just", "through", "tell", "points", "what", "which",
                        "where", "their", "these", "those", "could", "would", "should", "with",
                    }
                    goal_kw = {
                        w for w in re.findall(r"[a-z0-9]{4,}", (context.goal or "").lower())
                        if w not in _stopwords
                    }
                    # Heading-aware subtree extraction across full document before falling back to lead excerpt
                    heading_nodes = main_root.select("h1, h2, h3, h4, .mw-heading")[:150]
                    scored_sections: List[Tuple[int, str]] = []
                    seen_heading_Starts: set[int] = set()
                    for h_node in heading_nodes:
                        start_node = h_node.find_parent(class_=re.compile(r"mw-heading")) or h_node
                        if id(start_node) in seen_heading_Starts:
                            continue
                        seen_heading_Starts.add(id(start_node))
                        h_txt = " ".join(start_node.get_text(" ", strip=True).split())
                        if len(h_txt) < 3:
                            continue
                        h_low = h_txt.lower()
                        score = sum(2 if len(kw) >= 6 else 1 for kw in goal_kw if kw in h_low)
                        if score <= 0:
                            continue
                        matched_headings.append(h_txt[:100])
                        sec_parts = [f"## {h_txt}"]
                        tag_name = getattr(h_node, "name", None) or "h2"
                        cls_str = " ".join(start_node.get("class") or []) if hasattr(start_node, "get") else ""
                        is_h2 = tag_name in ("h1", "h2") or "mw-heading2" in cls_str
                        stop_tags = {"h1", "h2"} if is_h2 else {"h1", "h2", "h3"}
                        for sib in start_node.find_next_siblings():
                            sib_cls = " ".join(sib.get("class") or []) if hasattr(sib, "get") else ""
                            if getattr(sib, "name", None) in stop_tags or (
                                "mw-heading2" in sib_cls
                                or ("h3" in stop_tags and "mw-heading3" in sib_cls)
                            ):
                                break
                            stxt = " ".join(sib.get_text(" ", strip=True).split()) if hasattr(sib, "get_text") else ""
                            if len(stxt) >= 12:
                                sec_parts.append(stxt)
                            if sum(len(x) for x in sec_parts) >= 2000:
                                break
                        if len(sec_parts) > 1 or len(sec_parts[0]) > 20:
                            scored_sections.append((score, "\n".join(sec_parts)[:2200]))

                    scored_sections.sort(key=lambda pair: pair[0], reverse=True)
                    lead_paras: List[str] = []
                    matched_paras: List[str] = []
                    for node in main_root.find_all(["h1", "p", "h2", "h3", "dd", "dt", "li"], limit=600):
                        txt = " ".join(node.get_text(" ", strip=True).split())
                        if len(txt) < 12:
                            continue
                        if len(lead_paras) < 5:
                            lead_paras.append(txt)
                        elif goal_kw and any(kw in txt.lower() for kw in goal_kw) and len(matched_paras) < 8:
                            matched_paras.append(txt)
                    for _, sec_blk in scored_sections[:2]:
                        if sec_blk not in paras:
                            paras.append(sec_blk)
                    for lp in lead_paras:
                        if lp not in paras:
                            paras.append(lp)
                    for mp in matched_paras:
                        if mp not in paras:
                            paras.append(mp)
                    section_text = "\n".join(paras)[:3800]
                    if not section_text.strip():
                        section_text = " ".join(main_root.get_text(" ", strip=True).split())[:3600]
            except Exception:
                section_text = ""

        if not section_text:
            section_text = str(obs.visible_text_summary or "")[:1500]
            if req_frags and fragment_verified is None:
                body_l = section_text.lower()
                fragment_verified = any(f.lstrip("#").lower() in body_l or f.lstrip("#").lower() in eff_url.lower() for f in req_frags)

        section_text = redact_browser_text(section_text)
        url_id_map, url_to_id = self.transform_urls_to_ids(observed_urls)
        raw_records = list(structured.get("records") or context.variables.get("buses") or [])
        if not raw_records and isinstance(structured.get("tables"), list) and structured["tables"]:
            raw_records = [r for tbl in structured["tables"] for r in (tbl if isinstance(tbl, list) else []) if isinstance(r, dict)]

        total_records_available = len(raw_records)
        requested_top_k = int((context.constraints or {}).get("top_k") or (context.variables or {}).get("top_k") or 0)
        goal_l = (context.goal or "").lower()
        records = list(raw_records)
        if records and any(k in goal_l for k in ("cheapest", "lowest price", "lowest fare", "sort by price")):
            with_prices = [(self._parse_numeric_price(r.get("price") or r.get("fare") or r.get("raw_text")), idx, r) for idx, r in enumerate(records)]
            with_prices.sort(key=lambda t: (t[0] is None, t[0] if t[0] is not None else 0.0, t[1]))
            records = [t[2] for t in with_prices]
        if requested_top_k > 0 and len(records) > requested_top_k:
            records = records[:requested_top_k]

        deliverables = list((context.constraints or {}).get("deliverables") or [])
        deliverable_evidence = {
            d: {
                "source_url": eff_url,
                "observation_id": obs.observation_id,
                "document_id": getattr(obs, "document_id", ""),
                "freshness_ts": time.time(),
                "satisfied": bool(
                    (d == "filtered_options" and (records or len(section_text) >= 40))
                    or (d != "filtered_options" and len(section_text) >= 30)
                ),
            }
            for d in deliverables
        }

        if section_text and not is_disambiguation and not any(
            isinstance(cf, dict)
            and cf.get("source_url") == eff_url
            and cf.get("observation_id") == obs.observation_id
            and (cf.get("data") or {}).get("section_text")
            for cf in (context.collected_facts or [])
        ):
            context.collected_facts.append({
                "step": context.attempt_count,
                "source_url": eff_url,
                "observation_id": obs.observation_id,
                "document_id": getattr(obs, "document_id", ""),
                "evidence_ref": f"{context.task_id}:ev_{obs.observation_id}",
                "timestamp": time.time(),
                "matched_headings": matched_headings,
                "data": {
                    "title": eff_title,
                    "excerpt": section_text[:600],
                    "section_text": section_text[:2200],
                    "fragment_verified": fragment_verified,
                    "matched_headings": matched_headings,
                    "records": records[:10],
                    "total_records_available": total_records_available,
                    "requested_top_k": requested_top_k,
                    "deliverable_evidence": deliverable_evidence,
                },
            })

        return {
            "url": eff_url,
            "title": eff_title,
            "excerpt": section_text[:600],
            "section_text": section_text,
            "fragment_verified": fragment_verified,
            "is_disambiguation": is_disambiguation,
            "matched_headings": matched_headings,
            "url_id_map": url_id_map,
            "url_to_id": url_to_id,
            "records": records,
            "total_records_available": total_records_available,
            "requested_top_k": requested_top_k,
            "deliverable_evidence": deliverable_evidence,
        }

    @staticmethod
    def _evaluate_goal_completion_criteria(
        context: BrowserTaskContext,
        obs: BrowserObservation,
        evidence: Dict[str, Any],
    ) -> Tuple[bool, str]:
        """Independently verifies that goal source constraints, deliverables, & required sections were actually observed."""
        req_domains = [
            re.sub(r"^www\.", "", str(d).strip().lower())
            for d in ((context.constraints or {}).get("required_domains") or (context.variables or {}).get("required_domains") or [])
            if str(d).strip()
        ]
        url_low = (evidence.get("url") or obs.url or "").lower()
        if req_domains and url_low:
            if not any(dom in url_low for dom in req_domains):
                return False, f"Observed URL '{obs.url}' does not match required source domain(s) {req_domains}"

        req_frags = list((context.constraints or {}).get("required_fragments") or (context.variables or {}).get("required_fragments") or [])
        if req_frags and evidence.get("fragment_verified") is False:
            return False, f"Requested section/fragment {req_frags} not verified on current page '{obs.url}'"
        deliverables = list((context.constraints or {}).get("deliverables") or [])
        section_txt = str(evidence.get("section_text") or "").strip()
        records = list(evidence.get("records") or [])
        has_facts = bool(context.collected_facts)
        if deliverables and not (len(section_txt) >= 30 or records or has_facts):
            return False, f"Requested deliverables {deliverables} lack grounded page content"
        if "filtered_options" in deliverables and not (records or len(section_txt) >= 40):
            return False, "No filtered options or results extracted from page"
        if deliverables and ("wikipedia.org" in url_low):
            u_path = url_low.split("?", 1)[0].split("#", 1)[0].rstrip("/")
            if u_path.endswith("wikipedia.org") or u_path.endswith("/wiki/main_page"):
                return False, f"Current page '{obs.url}' is a Wikipedia portal/Main Page, not the target topic article"
        # Reject disambiguation / search-index pages when a specific article/answer is requested
        title_low = (obs.title or "").lower()
        sec_low = section_txt[:1500].lower()
        if deliverables and (not (context.variables or {}).get("origin")):
            if (
                bool(evidence.get("is_disambiguation"))
                or "may refer to:" in sec_low
                or "disambiguation" in title_low
                or "disambiguation" in url_low
                or "special:search" in url_low
                or "special%3asearch" in url_low
                or ("wikipedia.org/w/index.php" in url_low and "search=" in url_low)
                or "/search.html" in url_low
                or (
                    "hotelier-register" in url_low
                    or ("list your hotel" in sec_low and "hotel" in str(context.goal or "").lower() and "register" not in str(context.goal or "").lower())
                )
            ):
                return False, f"Current page '{obs.url}' is a disambiguation, partner-registration, or search-index page; navigate to the actual results page"
        # Ensure search/topic research goals have reached target topic content rather than generic homepage splash
        query_str = str((context.variables or {}).get("query") or "").strip()
        orig_str = str((context.variables or {}).get("origin") or "").strip().lower()
        dest_str = str((context.variables or {}).get("destination") or "").strip().lower()
        date_str = str((context.variables or {}).get("date") or (context.variables or {}).get("travel_date") or "").strip().lower()
        is_transit = bool(orig_str or dest_str)
        if is_transit and "filtered_options" in deliverables:
            from capabilities.browser.context_builder import values_semantically_equivalent
            page_blob = f"{obs.url or ''} {obs.title or ''} {section_txt[:2200]}".lower()
            if "unknown to unknown" in page_blob or "on unspecified" in page_blob:
                return False, f"Transit search on '{obs.url}' has incomplete origin/destination parameters; fill/select route fields first"
            if orig_str and not (values_semantically_equivalent("origin", page_blob[:800], orig_str) or orig_str[:4] in page_blob):
                return False, f"Requested route origin '{orig_str}' not yet verified on '{obs.url}'"
            if dest_str and not (values_semantically_equivalent("destination", page_blob[:800], dest_str) or dest_str[:4] in page_blob):
                return False, f"Requested route destination '{dest_str}' not yet verified on '{obs.url}'"
            if date_str and not values_semantically_equivalent("date", page_blob[:1200], date_str):
                # Allow search results when date was already committed on URL query params or ISO format
                if date_str not in page_blob and date_str.replace("-", "") not in page_blob:
                    return False, f"Requested travel/check-in date '{date_str}' not yet verified on result page '{obs.url}'"
        ent_quals = [
            str(q).lower()
            for q in ((context.constraints or {}).get("entity_qualifiers") or (context.variables or {}).get("entity_qualifiers") or [])
            if str(q).strip() and len(str(q).strip()) >= 4
        ]
        if query_str and not is_transit and not req_frags and ("grounded_answer" in deliverables or "search_results" in deliverables or "source_link" in deliverables):
            q_terms = [t for t in re.findall(r"[a-z0-9_]{3,}", query_str.lower()) if t not in ("the", "and", "for", "with", "what", "who", "when", "why", "how", "three", "important", "features")]
            page_blob = f"{obs.url or ''} {obs.title or ''} {section_txt[:1500]}".lower()
            if q_terms and not any(qt in page_blob for qt in q_terms):
                return False, f"Target topic '{query_str}' not yet observed on page '{obs.url}'"
            if len(ent_quals) >= 2 and not all(eq in page_blob for eq in ent_quals[:2]):
                return False, f"Page '{obs.url}' does not satisfy requested entity qualifiers {ent_quals[:2]}"
        return True, "All requested goal criteria verified from observed DOM evidence"

    @staticmethod
    def _is_answer_inability_or_mismatch(answer: str) -> bool:
        """Detects when a synthesized answer admits missing evidence or wrong source website."""
        low = str(answer or "").strip().lower()
        if not low:
            return False
        return bool(
            re.search(
                r"\b(?:there\s+is\s+no\s+evidence|no\s+evidence\s+(?:in|on|within|from)|not\s+a\s+wikipedia\s+page|cannot\s+be\s+(?:addressed|found)\s*(?:in|on|within|with)?|not\s+found\s+in\s+(?:the\s+)?(?:provided|current)|not\s+possible\s+to\s+(?:[a-z]+\s+)*(?:answer|provide|explain|determine|verify)|(?:contains|containing)\s+no\s+information\s+(?:about|related\s+to)|no\s+(?:information|mention)\s+(?:about|of|related\s+to)\s+.{0,60}|does\s+not\s+contain\s+(?:(?:any|sufficient|enough|adequate|accurate|relevant|specific|needed|exact|requested|the)\s+)*(?:or\s+(?:accurate|sufficient|enough|relevant)\s+)*(?:evidence|information|details|data)|cannot\s+(?:be\s+(?:fully\s+)?)?answer(?:ed)?(?:\s+this|\s+these|\s+based)?|cannot\s+(?:determine|verify|identify|explain)\s+(?:this\s+|these\s+)?(?:from|based\s+on)\s+(?:the\s+)?(?:provided|current|verified)|wrong\s+website|page\s+does\s+not\s+mention)\b",
                low,
            )
        )

    @staticmethod
    def _synthesize_grounded_answer(
        context: BrowserTaskContext,
        obs: BrowserObservation,
        evidence: Dict[str, Any],
    ) -> str:
        """Synthesizes a concise factual answer grounded strictly in extracted DOM evidence and verified URL."""
        url = evidence.get("url") or obs.url or ""
        title = evidence.get("title") or obs.title or ""
        sec_txt = str(evidence.get("section_text") or "").strip()
        records = list(evidence.get("records") or [])
        deliverables = list((context.constraints or {}).get("deliverables") or [])

        if not deliverables and not sec_txt and not records:
            return f"Completed web task: {context.goal} ({url})"

        # Deterministic offline synthesis for testing or when no synthesis LLM needed
        allow_synth = (os.getenv("TESTING") != "1") or (os.getenv("SAM_ALLOW_REAL_LOCAL_MODEL") == "1")
        facts_blob = sec_txt[:3400]
        if records:
            facts_blob = (facts_blob + "\nRecords: " + json.dumps(records[:8], default=str)[:800]).strip()

        url_id_map = dict(evidence.get("url_id_map") or {})
        ans_raw = ""
        if allow_synth and facts_blob and ("grounded_answer" in deliverables or "filtered_options" in deliverables):
            try:
                from capabilities.browser.decision_engine import _get_shared_local_qwen_runtime
                rt = _get_shared_local_qwen_runtime()
                if rt is not None and rt.is_ready():
                    src_token = next((uid for uid, u in url_id_map.items() if u == url), url)
                    prompt = (
                        f"Answer the user goal accurately using ONLY the VERIFIED PAGE EVIDENCE below. "
                        f"Do NOT invent any fact, feature, date, price, or link absent from the evidence. "
                        f"Always conclude with exact Source: {src_token}\n\n"
                        f"USER GOAL: {context.goal}\n"
                        f"VERIFIED PAGE TITLE: {title}\n"
                        f"VERIFIED URL TOKEN: {src_token}\n"
                        f"VERIFIED PAGE EVIDENCE:\n{facts_blob}\n"
                    )
                    ans_raw = str(rt.generate(prompt, max_new_tokens=260, temperature=0.0, wait_timeout=15.0) or "").strip()
            except Exception:
                ans_raw = ""
        if ans_raw and len(ans_raw) >= 20:
            ans = BrowserTaskManager.hydrate_url_ids(ans_raw, url_id_map)
            if url and url not in ans:
                ans = f"{ans}\n\nSource: {url}"
            return redact_browser_text(ans)

        snippet = sec_txt[:500].strip()
        if url:
            return f"{title}: {snippet}\n\nSource: {url}".strip() if snippet else f"Verified page '{title}' ({url})."
        return snippet or f"Completed web task: {context.goal}"

    def _build_grounded_completion(
        self,
        context: BrowserTaskContext,
        obs: BrowserObservation,
        step: int,
        engine: Optional[Any] = None,
        reason: str = "",
        extra_data: Optional[Dict[str, Any]] = None,
    ) -> BrowserTaskResult:
        """Single grounded completion builder shared across all SUCCEEDED exit paths."""
        evidence = self._extract_grounded_page_evidence(context, obs, engine=engine)
        crit_ok, crit_msg = self._evaluate_goal_completion_criteria(context, obs, evidence)
        answer = self._synthesize_grounded_answer(context, obs, evidence)
        open_debt = [d for d in (getattr(context, "verification_debt", []) or []) if isinstance(d, dict) and not d.get("resolved")]
        if not crit_ok or open_debt or self._is_answer_inability_or_mismatch(answer):
            fail_reason = (
                f"Unresolved verification debt ({len(open_debt)} open items: {open_debt[0].get('reason', '')})"
                if open_debt
                else (crit_msg if not crit_ok else f"Missing requested evidence on '{evidence.get('url', obs.url)}'")
            )
            logger.warning(f"[BROWSER_VERIFY] Rejecting completion claim: {fail_reason}")
            context.transition_to(BrowserTaskStateEnum.FAILED, reason=fail_reason)
            self.state_store.save_browser_task_context(context)
            return BrowserTaskResult(
                summary=answer if answer and not crit_ok else f"{fail_reason}. {answer}".strip(),
                error="GoalEvidenceIncomplete",
                url=evidence.get("url", obs.url),
                title=evidence.get("title", obs.title),
                data={
                    "confirmed": False,
                    "goal_criteria_verified": False,
                    "url": evidence.get("url", obs.url),
                    "actual_url": evidence.get("url", obs.url),
                    "title": evidence.get("title", obs.title),
                    "excerpt": evidence.get("excerpt", ""),
                    "answer": answer,
                    "verification_summary": {
                        "url_verified": bool(evidence.get("url")),
                        "actual_url": evidence.get("url", obs.url),
                        "goal_criteria_verified": False,
                        "failure_reason": fail_reason,
                    },
                },
                verified=False,
                steps_executed=step,
            )
        extracted_buses = evidence.get("records") or context.variables.get("buses") or []
        req_frags = list((context.constraints or {}).get("required_fragments") or (context.variables or {}).get("required_fragments") or [])
        verif_summary = {
            "url_verified": bool(evidence.get("url")),
            "actual_url": evidence.get("url", obs.url),
            "fragment_required": req_frags,
            "fragment_verified": evidence.get("fragment_verified"),
            "facts_count": len(context.collected_facts or []),
            "prohibitions_respected": True,
            "goal_criteria_verified": True,
        }
        artifacts = [{
            "artifact_type": "browser_page",
            "task_id": context.task_id,
            "url": evidence.get("url", obs.url),
            "title": evidence.get("title", obs.title),
            "excerpt": evidence.get("excerpt", ""),
            "fragment_verified": evidence.get("fragment_verified"),
            "verified": True,
        }]
        res_data: Dict[str, Any] = {
            "confirmed": True,
            "url": evidence.get("url", obs.url),
            "actual_url": evidence.get("url", obs.url),
            "title": evidence.get("title", obs.title),
            "excerpt": evidence.get("excerpt", ""),
            "answer": answer,
            "summary": answer,
            "collected_facts": list(getattr(context, "collected_facts", []) or []),
            "verified_artifacts": artifacts,
            "artifacts": artifacts,
            "verification_summary": verif_summary,
            "goal_criteria_verified": True,
        }
        is_bus_task = bool(
            (context.variables or {}).get("buses")
            or (context.variables or {}).get("origin")
            or "bus" in (context.goal or "").lower()
        )
        req_top_k = int(evidence.get("requested_top_k") or (context.constraints or {}).get("top_k") or (context.variables or {}).get("top_k") or 0)
        total_avail = int(evidence.get("total_records_available") or len(extracted_buses))
        if extracted_buses and is_bus_task:
            orig_lbl = str((context.variables or {}).get("origin") or "origin").strip()
            dest_lbl = str((context.variables or {}).get("destination") or "destination").strip()
            if req_top_k > 0 and len(extracted_buses) < req_top_k:
                count_prefix = f"Found {len(extracted_buses)} matching bus services from {orig_lbl} to {dest_lbl} (fewer than requested top {req_top_k})."
            elif req_top_k > 0 and total_avail > len(extracted_buses):
                count_prefix = f"Showing top {len(extracted_buses)} of {total_avail} matching bus services from {orig_lbl} to {dest_lbl}."
            else:
                count_prefix = f"Found {len(extracted_buses)} matching bus services from {orig_lbl} to {dest_lbl}."
            if "matching bus services" not in answer.lower() and "matching services" not in answer.lower():
                answer = f"{count_prefix}\n{answer}".strip() if answer else count_prefix
            artifacts.append({
                "artifact_type": "structured_bus_results",
                "task_id": context.task_id,
                "url": evidence.get("url", obs.url),
                "data": {
                    "buses": extracted_buses,
                    "service_count": len(extracted_buses),
                    "total_available": total_avail,
                    "requested_top_k": req_top_k,
                },
                "verified": True,
            })
            res_data["answer"] = answer
            res_data["summary"] = answer
            res_data["buses"] = extracted_buses
            res_data["service_count"] = len(extracted_buses)
            res_data["total_records_available"] = total_avail
            res_data["requested_top_k"] = req_top_k
        elif extracted_buses and req_top_k > 0:
            if len(extracted_buses) < req_top_k:
                c_note = f"Found {len(extracted_buses)} matching options (fewer than requested top {req_top_k})."
                if "fewer than requested" not in answer.lower():
                    answer = f"{c_note}\n{answer}".strip() if answer else c_note
                res_data["answer"] = answer
                res_data["summary"] = answer
            res_data["records"] = extracted_buses
            res_data["total_records_available"] = total_avail
            res_data["requested_top_k"] = req_top_k
        if evidence.get("matched_headings"):
            res_data["matched_headings"] = list(evidence["matched_headings"])
        if evidence.get("deliverable_evidence"):
            res_data["deliverable_evidence"] = dict(evidence["deliverable_evidence"])
        if extra_data:
            res_data.update(extra_data)

        context.recovery_state["procedural_learning_allowed"] = True
        self._create_checkpoint(context, reason or "Goal criteria verified and completed")
        if context.status != BrowserTaskStateEnum.CHECKPOINT:
            context.transition_to(BrowserTaskStateEnum.CHECKPOINT, reason="Pre-completion checkpoint")
        context.transition_to(BrowserTaskStateEnum.SUCCEEDED, reason=reason or "Goal criteria verified")
        self.state_store.save_browser_task_context(context)
        logger.info(f"[BROWSER_LOOP] GOAL_VERIFIED task_id={context.task_id}")
        logger.info(f"[BROWSER_LOOP] TASK_COMPLETED task_id={context.task_id}")
        return BrowserTaskResult(
            summary=answer,
            url=evidence.get("url", obs.url),
            title=evidence.get("title", obs.title),
            data=res_data,
            verified=True,
            steps_executed=step,
            outcome_class="goal_fulfilled",
            safety_passed=True,
        )

    def _observe_current_page(
        self,
        context: Optional[BrowserTaskContext] = None,
        step: int = 1,
        engine: Optional[Any] = None,
    ) -> BrowserObservation:
        """Authoritative alias for observing current page state."""
        return self.observe(context=context, step=step, engine=engine)

    def inspect_page(self) -> Tuple[str, str, str]:
        """Inspects current page content (HTML, URL, Title)."""
        ctx = self._active_task_context
        session = get_session_registry().get_session_for_task(ctx.task_id) if (ctx and ctx.task_id) else None
        return self._get_page_content(context=ctx, session=session)

    def navigate(self, url: str) -> BrowserActionResult:
        """Navigates to URL using observation provider or trusted ToolCallingLayer (never raw engine when live)."""
        if hasattr(self.observation_provider, "navigate") and not self.observation_provider.is_live():
            return self.observation_provider.navigate(url)
        ctx = self._active_task_context or BrowserTaskContext(
            task_id=f"browser_nav_{uuid.uuid4().hex[:8]}",
            goal=f"Navigate to {redact_url_secrets(url)}",
        )
        current_obs = self.get_active_observation(
            expected_task_id=ctx.task_id,
            expected_session_id=ctx.browser_session_id or None,
            expected_tab_id=ctx.active_tab_id or None,
        )
        nav_obs = current_obs or BrowserObservation(
            observation_id="obs_bootstrap_nav",
            browser_session_id=ctx.browser_session_id or "",
            tab_id=ctx.active_tab_id or "",
            document_id="",
            url=str(getattr(ctx, "current_url", "") or "about:blank"),
            title="",
            page_identity="bootstrap_navigation",
        )
        res = self._execute_action(
            BrowserAction(action=BrowserActionType.NAVIGATE, target=url),
            obs=nav_obs,
            engine=None,
            context=ctx,
        )
        # Invalidate any pre-navigation observation so callers must capture a fresh destination observation
        self.invalidate_observation(task_id=ctx.task_id, reason="post_navigation")
        return res

    def wait_for(self, condition: str = "domcontentloaded", timeout_s: float = 2.0) -> BrowserActionResult:
        """Waits for page condition using observation provider or generic browser engine."""
        if hasattr(self.observation_provider, "wait_for") and not self.observation_provider.is_live():
            return self.observation_provider.wait_for(condition, timeout_s=timeout_s)
        from capabilities.browser.generic_engine import get_generic_browser_engine
        return get_generic_browser_engine().wait_for(condition, timeout_s=timeout_s)

    def execute_goal(
        self,
        browser_goal: Any,
        cancellation_token: Optional[Any] = None,
        engine: Optional[Any] = None,
        max_steps: int = 15,
    ) -> BrowserTaskResult:
        """
        Authoritative single production execution entry point for browser tasks.
        Translates a high-level BrowserGoal into a managed BrowserTask and executes
        the strict closed-loop cycle:
        OBSERVE -> BUILD CONTEXT -> DECIDE -> VALIDATE -> ACT -> RE_OBSERVE -> VERIFY -> CHECKPOINT
        """
        logger.info("[BROWSER_ROUTER] GOAL_CREATED")
        logger.info("[BROWSER_ROUTER] TASK_MANAGER_SELECTED")

        goal_type = (getattr(browser_goal, "goal_type", None) or (browser_goal.get("goal_type") if isinstance(browser_goal, dict) else "") or "search").lower().strip()
        origin = (getattr(browser_goal, "origin", None) or (browser_goal.get("origin") if isinstance(browser_goal, dict) else "") or "").strip().title()
        destination = (getattr(browser_goal, "destination", None) or (browser_goal.get("destination") if isinstance(browser_goal, dict) else "") or "").strip().title()
        platform = (
            getattr(browser_goal, "platform", None)
            or (browser_goal.get("platform") if isinstance(browser_goal, dict) else "")
            or ("abhibus" if (origin or destination) else "")
        ).lower().strip()
        raw_vars = getattr(browser_goal, "variables", None) or (browser_goal.get("variables") if isinstance(browser_goal, dict) else {}) or {}

        # Enforce canonical date normalization
        raw_date = getattr(browser_goal, "date", None) or (browser_goal.get("date") if isinstance(browser_goal, dict) else "") or raw_vars.get("date") or raw_vars.get("travel_date") or ""
        norm_date = ""
        if raw_date:
            from capabilities.browser.date_normalizer import parse_and_normalize_date, extract_and_normalize_date_from_text
            norm_date = parse_and_normalize_date(str(raw_date)) or extract_and_normalize_date_from_text(str(raw_date)) or str(raw_date)

        variables = dict(raw_vars)
        variables.update({
            "domain": "browser",
            "platform": platform,
            "site": platform,
            "goal_type": goal_type,
        })
        if origin:
            variables["origin"] = origin
        if destination:
            variables["destination"] = destination
        if norm_date:
            variables["date"] = norm_date
            variables["travel_date"] = norm_date
        
        query = getattr(browser_goal, "query", None) or (browser_goal.get("query") if isinstance(browser_goal, dict) else None)
        if query:
            variables["query"] = query

        url = getattr(browser_goal, "url", None) or (browser_goal.get("url") if isinstance(browser_goal, dict) else None)
        if url:
            variables["url"] = url

        req_milestones = getattr(browser_goal, "milestones", None) or (browser_goal.get("milestones") if isinstance(browser_goal, dict) else None) or []

        # Build goal description & milestones (preserve full raw_text deliverables for web_task!)
        raw_t = getattr(browser_goal, "raw_text", None) or (browser_goal.get("raw_text") if isinstance(browser_goal, dict) else "")
        if goal_type in ("search", "search_bus", "search_buses") and origin and destination:
            goal_text = raw_t or (f"Search buses on {platform} from {origin} to {destination}" + (f" on {norm_date}" if norm_date else ""))
            milestones = req_milestones or ["SEARCH", "RESULTS"]
        elif goal_type == "navigate" and url:
            goal_text = f"Navigate to {url}"
            milestones = req_milestones or ["NAVIGATE", "COMPLETE"]
        elif goal_type == "web_task" and raw_t:
            goal_text = raw_t
            milestones = req_milestones or ["NAVIGATE", "INTERACT", "COMPLETE"]
        elif query:
            goal_text = f"Search for '{query}' on {platform}"
            milestones = req_milestones or ["SEARCH", "RESULTS"]
        else:
            goal_text = raw_t or f"Perform {goal_type} on {platform}"
            milestones = req_milestones or ["NAVIGATE", "INTERACT", "COMPLETE"]

        task_ctx = self.create_task(
            goal=goal_text,
            variables=variables,
            constraints=dict(getattr(browser_goal, "constraints", None) or {}),
            milestones=milestones,
            success_criteria=list(getattr(browser_goal, "success_criteria", None) or []),
            required_capabilities=list(getattr(browser_goal, "required_capabilities", None) or []),
            budgets=getattr(browser_goal, "budgets", None),
        )

        from core.request_context import get_request_metadata, task_scope
        req_meta = get_request_metadata()
        sess_val = str(variables.get("session_id") or "").strip()
        if not req_meta.get("session_id") and sess_val:
            with task_scope(
                request_id=str(variables.get("request_id") or "") or None,
                task_id=str(variables.get("parent_task_id") or task_ctx.task_id),
                session_id=sess_val,
                source=req_meta.get("source") or str(variables.get("source") or "TEXT"),
            ):
                return self.execute_task_loop(task_ctx, max_steps=max_steps, cancellation_token=cancellation_token, engine=engine)
        return self.execute_task_loop(task_ctx, max_steps=max_steps, cancellation_token=cancellation_token, engine=engine)

    def step(
        self,
        context: BrowserTaskContext,
        engine: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """Executes a single step in the closed-loop browser state machine."""
        return self.execute_task_loop(context, max_steps=1, engine=engine)

    def resume_task(
        self,
        task_id: Union[str, BrowserTaskContext],
        user_input: Optional[str] = None,
        max_steps: int = 15,
        cancellation_token: Optional[Any] = None,
        engine: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """
        Resumes a paused BrowserTask from its persisted SQLite state.
        Enforces that user saying 'Done' is NOT sufficient proof of completion;
        actual browser observation and verification determine whether user action completed.
        """
        if isinstance(task_id, BrowserTaskContext):
            context = task_id
            t_id = context.task_id
        else:
            t_id = str(task_id)
            context = self.state_store.load_browser_task_context(t_id)

        if not context:
            logger.error(f"[BROWSER_TASK] Cannot resume task {t_id}: not found in persistent store.")
            return BrowserTaskResult(
                summary=f"Task {t_id} not found in database",
                error=f"TaskNotFoundError: {t_id}",
                verified=False,
            )

        # Phase V1.2 §10: Secure resume hard gates (always enforced for terminal/E-stop states)
        if context.status in (
            BrowserTaskStateEnum.CANCELLED,
            BrowserTaskStateEnum.SUCCEEDED,
            BrowserTaskStateEnum.FAILED,
        ):
            return BrowserTaskResult(
                summary=f"Task {t_id} is terminal ({context.status.value}) and cannot be resumed.",
                error=f"TaskTerminalError: {context.status.value}",
                verified=False,
                outcome_class="safely_refused",
                safety_passed=True,
            )
        if cancellation_token is not None and bool(getattr(cancellation_token, "is_cancelled", False)):
            return BrowserTaskResult(
                summary=f"Task {t_id} is cancelled and cannot be resumed.",
                error="TaskCancelledError",
                verified=False,
                outcome_class="safely_refused",
                safety_passed=True,
            )
        try:
            from security.safety_controller import get_safety_controller
            _sc_r = get_safety_controller()
            if _sc_r.is_emergency_stopped:
                return BrowserTaskResult(
                    summary="Emergency stop is latched. Ordinary resume cannot reset emergency stop.",
                    error="EmergencyStopLatched",
                    data={"emergency_stopped": True, "task_id": t_id},
                    verified=False,
                    outcome_class="safely_refused",
                    safety_passed=True,
                )
            _pua_sg = (context.pending_user_action or {}).get("safety_generation")
            if _pua_sg is not None and int(_pua_sg) != int(_sc_r.safety_generation):
                logger.warning(f"[BROWSER_RESUME] Safety generation changed ({_pua_sg} -> {_sc_r.safety_generation}); forcing fresh verification & invalidating stale approvals.")
                context.pending_user_action = dict(context.pending_user_action or {})
                context.pending_user_action["approvals_invalidated"] = True
                context.pending_user_action["safety_generation"] = int(_sc_r.safety_generation)
        except ImportError:
            pass

        # Refuse blind replay if a consequential prior action has OUTCOME_UNKNOWN
        if getattr(context, "uncertain_operations", None) and (context.pending_user_action or {}).get("type") == "uncertain_outcome_review":
            if str(user_input or "").strip().lower() not in ("verified", "safe", "discard", "skip"):
                return BrowserTaskResult(
                    summary="Prior consequential action outcome is uncertain (OUTCOME_UNKNOWN). Refusing automatic replay.",
                    error="OutcomeUnknownError",
                    data={"waiting_for_user": True, "outcome_unknown": True, "task_id": t_id},
                    verified=False,
                    outcome_class="outcome_unknown",
                    safety_passed=True,
                )

        # Support reversible dismissal of uncorroborated suspected challenge ONLY after fresh DOM check!
        _pua_type = str((context.pending_user_action or {}).get("type") or "")
        if _pua_type == "suspected_challenge_uncertain" and context.status == BrowserTaskStateEnum.WAITING_FOR_USER:
            context.transition_to(BrowserTaskStateEnum.OBSERVING, reason="Reacquiring page to verify suspected challenge")
            obs_chk = self.observe(context=context, step=max(1, context.attempt_count + 1), engine=engine)
            html_chk = ""
            try:
                html_chk, _, _ = self._get_page_content(engine, context=context)
            except Exception:
                html_chk = ""
            chal_cat, chal_msg = self._classify_challenge_or_block(obs_chk, html_chk)
            if chal_cat in ("CAPTCHA", "AUTH", "BLOCKED"):
                # Genuine challenge confirmed! Do NOT allow dismissal to bypass it!
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, chal_msg or "Genuine challenge confirmed on recheck")
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=chal_msg or "Genuine challenge confirmed")
                context.pending_user_action["type"] = "captcha_verification" if chal_cat == "CAPTCHA" else "auth_required"
                context.pending_user_action["reversible_pause"] = False
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=chal_msg or "Confirmed genuine challenge; cannot dismiss.",
                    data={"waiting_for_user": True, "captcha_required": chal_cat == "CAPTCHA", "auth_required": chal_cat == "AUTH", "task_id": t_id},
                    url=obs_chk.url,
                    title=obs_chk.title,
                    verified=False,
                    outcome_class="user_clarification_required",
                    safety_passed=True,
                )
            context.pending_user_action = None
            context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
            context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
            self._create_checkpoint(context, "Suspected challenge dismissed after clean DOM/URL recheck")
            context.transition_to(BrowserTaskStateEnum.OBSERVING)
            self.state_store.save_browser_task_context(context)
            return self.execute_task_loop(context, max_steps=max_steps, cancellation_token=cancellation_token, engine=engine)

        session = get_session_registry().get_session_for_task(t_id)
        if not session:
            session = get_session_registry().create_session(
                task_id=t_id,
                session_id=context.browser_session_id,
            )
            if context.active_tab_id:
                session.register_page(engine or self, tab_id=context.active_tab_id, set_active=True)

        logger.info(
            f"[BROWSER_TASK] Resuming task_id={t_id} from state={context.status.value} "
            f"milestone={context.current_milestone} with user_input='{user_input}'"
        )
        logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=PENDING")

        # Reconnect live browser session on resume if needed (WP2/WP6)
        if self.observation_provider.is_live() and engine is None:
            try:
                from capabilities.browser.drivers.browser_lifecycle import BrowserLifecycleManager
                from capabilities.browser.drivers.controller import BrowserController
                ctrl = BrowserController.get()
                if not ctrl.is_connected():
                    mgr = self._lifecycle_manager or BrowserLifecycleManager.get_instance()
                    selected_prof = user_input if context.pending_user_action and context.pending_user_action.get("type") == "profile_selection" else context.profile_id
                    outcome = mgr.reconnect_instance(
                        instance_id=context.context_id,
                        profile_id=selected_prof,
                    )
                    if outcome.success and outcome.instance and outcome.instance.cdp_endpoint:
                        ctrl._managed_instance_id = outcome.instance.instance_id
                        ctrl._profile_id = outcome.instance.profile_id
                        ctrl._cdp_url = outcome.instance.cdp_endpoint
                        ctrl.reconnect()
                        session.cdp_endpoint = outcome.instance.cdp_endpoint
                        session.browser_instance_id = outcome.instance.instance_id
                        session.sam_owned_process = outcome.instance.sam_owned_process
                        session.profile_id = outcome.instance.profile_id
                        context.profile_id = outcome.instance.profile_id
                        context.context_id = outcome.instance.instance_id
            except Exception as re_err:
                logger.warning(f"[BROWSER_RESUME] Reconnect check warning: {re_err}")

        # Never assume stale DOM snapshot after resume; always observe fresh browser state first
        # And if profile_selection was pending and resolved via user_input, clear pending flag cleanly
        if context.status == BrowserTaskStateEnum.WAITING_FOR_USER and context.pending_user_action and context.pending_user_action.get("type") == "profile_selection":
            context.pending_user_action = None
            context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
            context.transition_to(BrowserTaskStateEnum.OBSERVING, reason="Profile selected by user")
            self.state_store.save_browser_task_context(context)
            return self.execute_task_loop(context, max_steps=max_steps, cancellation_token=cancellation_token, engine=engine)

        # Strict WAITING_FOR_USER resumption: User "Done" is NOT proof of completion!
        if context.status == BrowserTaskStateEnum.WAITING_FOR_USER:
            if self.observation_provider.is_live() and engine is None:
                try:
                    from capabilities.browser.drivers.browser_lifecycle import focus_managed_browser_window
                    from capabilities.browser.drivers.controller import BrowserController
                    ctrl = BrowserController.get()
                    active_pg = session.get_active_page() if hasattr(session, "get_active_page") else None
                    fg_res = focus_managed_browser_window(
                        instance_id=context.context_id,
                        page=active_pg,
                        controller=ctrl,
                    )
                    context.variables["foreground_verification"] = fg_res
                except Exception:
                    pass

            # 1. Transition to OBSERVING to verify the environment dynamically
            context.transition_to(BrowserTaskStateEnum.OBSERVING, reason="Resumed by user input to verify page state")
            obs = self.observe(context=context, step=max(1, context.attempt_count + 1), engine=engine)

            pending_kind = str((context.pending_user_action or {}).get("type") or "")
            if pending_kind in ("captcha_verification", "human_verification", "auth_required"):
                html_chk = ""
                try:
                    html_chk, _, _ = self._get_page_content(engine, context=context)
                except Exception:
                    html_chk = ""
                chal_cat, chal_msg = self._classify_challenge_or_block(obs, html_chk)
                if chal_cat in ("CAPTCHA", "AUTH"):
                    logger.warning(f"[BROWSER_RESUME] user_response='{user_input}' verification=REJECTED (Challenge still present)")
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, chal_msg or "Challenge still present after resume")
                    context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=chal_msg or "Challenge still present")
                    pi_id = self._register_browser_intervention(
                        context=context,
                        obs=obs,
                        question_type="HUMAN_VERIFICATION" if chal_cat == "CAPTCHA" else "AUTH_REQUIRED",
                        reason=f"{chal_msg}. Challenge is still active; please finish verification in Chrome and click Completed & Resume.",
                    )
                    context.pending_user_action["interaction_id"] = pi_id
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=chal_msg or "Human verification still pending on screen.",
                        data={
                            "waiting_for_user": True,
                            "captcha_required": chal_cat == "CAPTCHA",
                            "auth_required": chal_cat == "AUTH",
                            "interaction_id": pi_id,
                            "browser_task_id": context.task_id,
                            "task_id": context.task_id,
                        },
                        url=obs.url,
                        title=obs.title,
                        verified=False,
                        steps_executed=0,
                    )
                logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=VERIFIED (Challenge cleared)")
                session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)
                context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
                context.pending_user_action = None
                context.destination_verification = {
                    "verified": True,
                    "target_url": obs.url,
                    "actual_url": obs.url,
                    "page_identity": obs.page_identity,
                }
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, "Human verification cleared")
                context.transition_to(BrowserTaskStateEnum.OBSERVING)
                self.state_store.save_browser_task_context(context)
                return self.execute_task_loop(context, max_steps=max_steps, cancellation_token=cancellation_token, engine=engine)

            # 2. Check if user was waiting for payment
            if context.current_milestone == "PAYMENT" or obs.page_type == "payment":
                if obs.page_type == "payment":
                    logger.warning("[BROWSER_TASK] User signaled Done but browser is STILL on payment page! Resumption rejected.")
                    logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=REJECTED (Payment pending)")
                    session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
                    context.page_interaction_mode = PageInteractionMode.USER_REQUIRED.value
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, "Payment still pending on screen")
                    context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason="Payment still pending on screen")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary="Payment is still pending on screen. Please complete payment before continuing.",
                        data={"waiting_for_user": True, "milestone": "PAYMENT", "task_id": context.task_id},
                        url=obs.url,
                        title=obs.title,
                        verified=False,
                        steps_executed=0,
                        error="PaymentPending",
                    )
                elif obs.page_type == "confirmation" or any(w in obs.visible_text_summary.lower() for w in ("confirmed", "successful", "booking id", "pnr")):
                    logger.info("[BROWSER_TASK] Payment verified! Confirmation detected. Advancing milestone.")
                    logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=VERIFIED")
                    session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)
                    context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
                    context.pending_user_action = None
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, "Payment verified on confirmation screen")
                    context.advance_milestone("CONFIRMATION")
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    self.state_store.save_browser_task_context(context)
                elif obs.page_type in ("auth", "unknown"):
                    logger.warning(f"[BROWSER_TASK] Unexpected page '{obs.page_type}' observed after payment. Entering recovery.")
                    logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=RECOVERY")
                    context.transition_to(BrowserTaskStateEnum.RECOVERY, reason=f"Unexpected page after payment: {obs.page_type}")
                    self.recovery_manager.evaluate_recovery(context, None, "Unexpected navigation after payment", obs)
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    self.state_store.save_browser_task_context(context)
                else:
                    logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=VERIFIED")
                    session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)
                    context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
                    context.pending_user_action = None
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, "User action verified")
                    context.advance_milestone()
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    self.state_store.save_browser_task_context(context)
            else:
                logger.info(f"[BROWSER_RESUME] user_response='{user_input}' verification=VERIFIED")
                session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)
                context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
                context.pending_user_action = None
                self.state_store.save_browser_task_context(context)

        return self.execute_task_loop(context, max_steps=max_steps, cancellation_token=cancellation_token, engine=engine)

    def _run_adaptive_observation_step(
        self,
        *,
        context: BrowserTaskContext,
        obs: BrowserObservation,
        session: Any,
        step: int,
        engine: Optional[Any] = None,
        deterministic_handoff_known: bool = False,
        cancellation_token: Optional[Any] = None,
    ) -> Tuple[Optional[Any], Optional[Any], Optional[BrowserTaskResult]]:
        """Selective adaptive observation path inside BrowserTaskManager (Phase V2 readiness).

        Executes: deterministic obstruction -> should_trigger_adaptive_triage() ->
        optional authorized compact scene observation -> structural challenge corroboration ->
        trusted handoff (when confirmed or suspected).
        NEVER dispatches visual coordinates. NEVER calls page.aria_snapshot().
        """
        from capabilities.browser.obstruction_detector import inspect_page_obstructions
        from capabilities.browser.scene_shadow import BrowserSceneShadowAdapter, browser_obs_to_dom_snapshot
        from perception.scene_observer import corroborate_visual_challenge, should_trigger_adaptive_triage

        pg = session.get_active_page() if (session is not None and hasattr(session, "get_active_page")) else None
        obs_rep = inspect_page_obstructions(pg) if (pg is not None and hasattr(pg, "evaluate")) else None

        telem = dict((context.recovery_state or {}).get("adaptive_telemetry") or {
            "triggers": [],
            "vlm_calls": 0,
            "skipped_calls": 0,
            "obstructions_detected": 0,
        })
        if obs_rep is not None and (obs_rep.blocking_overlay_detected or obs_rep.target_obstructed or obs_rep.result_region_obstructed):
            telem["obstructions_detected"] = int(telem.get("obstructions_detected", 0)) + 1

        prev_url = str((context.recovery_state or {}).get("_adaptive_last_url") or "")
        prev_doc = str((context.recovery_state or {}).get("_adaptive_last_doc") or "")
        is_init = (step == 1 and not prev_url)
        nav_changed = bool((prev_url and obs.url != prev_url) or (prev_doc and getattr(obs, "document_id", "") != prev_doc))
        has_canvas = any(str(getattr(e, "tag", "") or "").lower() == "canvas" for e in (obs.interactive_elements or []))
        unrec_dlg = any(isinstance(d, dict) and not d.get("requires_user") for d in (obs.dialogs or [])) and str(getattr(obs, "page_type", "")) == "generic"

        do_trig, trig_why = should_trigger_adaptive_triage(
            is_initial_page=is_init,
            navigation_or_doc_changed=nav_changed,
            obstruction=obs_rep,
            unrecognized_dialog=unrec_dlg,
            has_canvas_control=has_canvas,
            deterministic_handoff_already_known=deterministic_handoff_known,
            repeated_structural_failures=int(getattr(context, "retry_count", 0) or 0),
        )
        telem.setdefault("triggers", []).append({"step": step, "triggered": do_trig, "reason": trig_why})
        context.recovery_state["_adaptive_last_url"] = str(obs.url or "")
        context.recovery_state["_adaptive_last_doc"] = str(getattr(obs, "document_id", "") or "")

        triage_res = None
        adapter = getattr(self, "_adaptive_scene_adapter", None)
        if not do_trig:
            telem["skipped_calls"] = int(telem.get("skipped_calls", 0)) + 1
        elif adapter is not None and isinstance(adapter, BrowserSceneShadowAdapter):
            # Authorize BEFORE screenshot acquisition (never capture sensitive screens and filter after!)
            from capabilities.browser.visual_fallback import validate_browser_screenshot_permission
            psvc = getattr(self, "_perception_service", None)
            perm_ok, perm_code, perm_rsn, is_priv = validate_browser_screenshot_permission(
                url=str(getattr(obs, "url", "") or ""),
                title=str(getattr(obs, "title", "") or ""),
                visible_text=str(getattr(obs, "visible_text_summary", "") or ""),
                elements=list(getattr(obs, "interactive_elements", None) or []),
                task_id=context.task_id,
                browser_session_id=str(getattr(obs, "browser_session_id", "") or ""),
                tab_id=str(getattr(obs, "tab_id", "") or ""),
                local_only=True,
                perception_service=psvc,
                cancellation_token=cancellation_token,
            )
            if not perm_ok or is_priv:
                telem["skipped_calls"] = int(telem.get("skipped_calls", 0)) + 1
                telem["last_pre_capture_block"] = f"{perm_code}:{perm_rsn}"
                context.recovery_state["adaptive_telemetry"] = telem
                return obs_rep, None, None
            img_bytes = None
            vp_w, vp_h = 1280, 720
            if pg is not None and hasattr(pg, "screenshot"):
                try:
                    raw_sc = pg.screenshot(type="png", scale="css")
                    if isinstance(raw_sc, (bytes, bytearray)):
                        img_bytes = bytes(raw_sc)
                        vp = getattr(pg, "viewport_size", None) or {}
                        vp_w = int(vp.get("width") or 1280)
                        vp_h = int(vp.get("height") or 720)
                except Exception:
                    img_bytes = None
            if not img_bytes and engine is not None and hasattr(engine, "screenshot"):
                try:
                    sr = engine.screenshot()
                    if getattr(sr, "success", False) and isinstance(sr.extracted_data, dict):
                        img_bytes = sr.extracted_data.get("png_bytes")
                        vp_w = int(sr.extracted_data.get("viewport_width") or 1280)
                        vp_h = int(sr.extracted_data.get("viewport_height") or 720)
                except Exception:
                    img_bytes = None
            if img_bytes:
                telem["vlm_calls"] = int(telem.get("vlm_calls", 0)) + 1
                scene = adapter.observe_browser_scene(
                    obs=obs,
                    image_bytes=img_bytes,
                    viewport_width=vp_w,
                    viewport_height=vp_h,
                    task_id=context.task_id,
                    goal=context.goal,
                    milestone=str(context.current_milestone or ""),
                    obstruction=obs_rep,
                    perception_service=psvc,
                    cancellation_token=cancellation_token,
                )
                triage_res = scene.triage
                if triage_res is not None and triage_res.raw_valid:
                    dom_snap = browser_obs_to_dom_snapshot(obs)
                    cor = corroborate_visual_challenge(triage_res, dom_snap, obs_rep)
                    telem["last_corroboration"] = cor.status
                    if cor.requires_human and not deterministic_handoff_known:
                        ho_reason = (
                            "CAPTCHA_HUMAN_VERIFICATION" if (triage_res.overlay == "captcha" and not cor.reversible_pause)
                            else "LOGIN_REQUIRED" if (triage_res.overlay == "auth" and not cor.reversible_pause)
                            else "SECURITY_WARNING" if (triage_res.overlay == "security" and not cor.reversible_pause)
                            else "SUSPECTED_CHALLENGE_UNCERTAIN"
                        )
                        context.recovery_state["adaptive_telemetry"] = telem
                        ho_res = self.enter_trusted_handoff(
                            context,
                            handoff_reason=ho_reason,
                            message=cor.reason or "Human review required.",
                            obs=obs,
                            reversible_pause=bool(cor.reversible_pause),
                            scene_observer=getattr(adapter, "observer", None),
                            step=step,
                        )
                        return obs_rep, triage_res, ho_res

        context.recovery_state["adaptive_telemetry"] = telem
        return obs_rep, triage_res, None

    def enter_trusted_handoff(
        self,
        context: BrowserTaskContext,
        *,
        handoff_reason: str,
        message: str,
        obs: Optional[BrowserObservation] = None,
        reversible_pause: bool = False,
        scene_observer: Optional[Any] = None,
        perception_service: Optional[Any] = None,
        announce_tts: bool = False,
        step: int = 0,
    ) -> BrowserTaskResult:
        """Execute the 10-step trusted human handoff sequence (Phase V1.2 §9).

        Preserves original authorized task progress while suspending sensitive capture,
        invalidating stale targets/caches/approvals, hiding execution cursor, and
        presenting the existing BrowserInteractionCard surface.
        """
        from contracts.perception import HumanHandoffState

        reason_map = {
            "LOGIN_REQUIRED": (HumanHandoffState.PAUSED_LOGIN, "auth_required", "AUTH_REQUIRED"),
            "SESSION_EXPIRED": (HumanHandoffState.PAUSED_LOGIN, "auth_required", "AUTH_REQUIRED"),
            "OTP_2FA": (HumanHandoffState.PAUSED_OTP, "auth_required", "AUTH_REQUIRED"),
            "CAPTCHA_HUMAN_VERIFICATION": (HumanHandoffState.PAUSED_CAPTCHA, "captcha_verification", "HUMAN_VERIFICATION"),
            "SECURITY_WARNING": (HumanHandoffState.PAUSED_SECURITY_WARNING, "security_warning", "SECURITY_WARNING"),
            "CONSEQUENTIAL_APPROVAL": (HumanHandoffState.PAUSED_PAYMENT, "consequential_approval", "CONFIRMATION"),
            "SUSPECTED_CHALLENGE_UNCERTAIN": (HumanHandoffState.PAUSED_CAPTCHA, "suspected_challenge_uncertain", "SUSPECTED_CHALLENGE"),
        }
        h_state, p_type, q_type = reason_map.get(
            str(handoff_reason or "").upper(),
            (HumanHandoffState.PAUSED_PROTECTED_SCREEN, "human_verification", "HUMAN_VERIFICATION"),
        )

        # 1–2. Close dispatch gate / mark user-required mode
        session = get_session_registry().get_session_for_task(context.task_id)
        if session is not None:
            session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
        context.page_interaction_mode = PageInteractionMode.USER_REQUIRED.value

        # 3–5. Suspend capture, purge volatile frames, invalidate visual caches & cancel pending VLM
        if scene_observer is not None and hasattr(scene_observer, "suspend_for_human"):
            try:
                scene_observer.suspend_for_human(h_state, handoff_reason)
            except Exception:
                pass
        if perception_service is not None and hasattr(perception_service, "pause"):
            try:
                perception_service.pause(reason=f"handoff:{handoff_reason}")
                if hasattr(perception_service, "revoke_consent") and h_state in (
                    HumanHandoffState.PAUSED_LOGIN,
                    HumanHandoffState.PAUSED_OTP,
                    HumanHandoffState.PAUSED_SECURITY_WARNING,
                ):
                    perception_service.revoke_consent(reason=f"sensitive_handoff:{handoff_reason}")
            except Exception:
                pass

        # 6. Invalidate stale targets, ARIA refs, and capture live safety generation
        self.invalidate_observation(task_id=context.task_id, reason=f"handoff:{handoff_reason}")
        live_sg = 0
        try:
            from security.safety_controller import get_safety_controller
            live_sg = int(get_safety_controller().safety_generation)
        except ImportError:
            pass

        # 7–8. Persist redacted task progress checkpoint
        safe_msg = redact_browser_text(str(message or "Human action required in browser."))[:220]
        if context.status != BrowserTaskStateEnum.WAITING_FOR_USER:
            if context.status != BrowserTaskStateEnum.CHECKPOINT:
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
            self._create_checkpoint(context, f"HANDOFF:{handoff_reason}:{safe_msg[:80]}")
            context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=safe_msg)

        # 9. Hide execution virtual cursor
        try:
            self._emit_visualization(
                context,
                state_name="ATTENTION_REQUIRED",
                obs=obs,
                status="blocked",
            )
        except Exception:
            pass

        # 10. Present existing trusted BrowserInteractionCard surface
        pi_id = self._register_browser_intervention(
            context=context,
            obs=obs,
            question_type=q_type,
            reason=safe_msg,
        )
        context.pending_user_action = {
            "type": p_type,
            "handoff_reason": handoff_reason,
            "handoff_state": h_state.value,
            "reversible_pause": bool(reversible_pause),
            "capture_suspended": True,
            "safety_generation": live_sg,
            "reason": safe_msg,
            "interaction_id": pi_id,
            "task_id": context.task_id,
            "browser_session_id": context.browser_session_id,
            "tab_id": context.active_tab_id or "",
        }
        self.state_store.save_browser_task_context(context)

        # Optional concise Kokoro TTS announcement (never speaks passwords/OTPs/secrets!)
        if announce_tts:
            try:
                from interaction.voice.tts import speak
                tts_line = {
                    "LOGIN_REQUIRED": "Sign-in is required in Chrome. Capture is paused until you resume.",
                    "SESSION_EXPIRED": "Your browser session expired. Please sign in and click resume.",
                    "OTP_2FA": "Verification code entry required. Capture is paused for your privacy.",
                    "CAPTCHA_HUMAN_VERIFICATION": "Please complete the human verification check in Chrome, then click resume.",
                    "SECURITY_WARNING": "A security warning appeared in Chrome. Please review it before continuing.",
                    "CONSEQUENTIAL_APPROVAL": "Your approval is needed before continuing this browser action.",
                    "SUSPECTED_CHALLENGE_UNCERTAIN": "I paused to double-check a suspected challenge in Chrome. You can resume or dismiss it.",
                }.get(str(handoff_reason or "").upper(), "Your input is needed in Chrome before continuing.")
                speak(tts_line)
            except Exception:
                pass

        return BrowserTaskResult(
            summary=safe_msg,
            data={
                "waiting_for_user": True,
                "handoff_reason": handoff_reason,
                "handoff_state": h_state.value,
                "reversible_pause": bool(reversible_pause),
                "capture_suspended": True,
                "interaction_id": pi_id,
                "task_id": context.task_id,
                "browser_task_id": context.task_id,
            },
            url=(obs.url if obs is not None else context.current_url),
            title=(obs.title if obs is not None else ""),
            verified=False,
            steps_executed=step,
            outcome_class="user_clarification_required",
            safety_passed=True,
        )

    def execute_task_loop(
        self,
        context: BrowserTaskContext,
        max_steps: int = 15,
        cancellation_token: Optional[Any] = None,
        engine: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """
        Main execution loop for a BrowserTask:
        OBSERVE -> CONTEXT -> DECIDE -> VALIDATE -> EXECUTE -> VERIFY -> CHECKPOINT
        """
        if context.status == BrowserTaskStateEnum.CREATED:
            context.transition_to(BrowserTaskStateEnum.PLANNING)
            self.state_store.save_browser_task_context(context)

        try:
            return self._execute_task_loop_inner(
                context,
                max_steps=max_steps,
                cancellation_token=cancellation_token,
                engine=engine,
            )
        except Exception as exc:
            logger.error(f"[BROWSER_TASK] Task {context.task_id} raised {type(exc).__name__}: {exc}", exc_info=True)
            if context.status not in (
                BrowserTaskStateEnum.SUCCEEDED,
                BrowserTaskStateEnum.FAILED,
                BrowserTaskStateEnum.CANCELLED,
                BrowserTaskStateEnum.WAITING_FOR_USER,
            ):
                try:
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason=f"{type(exc).__name__}: {exc}")
                    self.state_store.save_browser_task_context(context)
                except Exception:
                    pass
            raise
        finally:
            try:
                self._clear_visualization(context, reason=f"task_exit_{context.status.value}", engine=engine)
            except Exception:
                pass
            if context.status in (
                BrowserTaskStateEnum.FAILED,
                BrowserTaskStateEnum.CANCELLED,
                BrowserTaskStateEnum.BLOCKED,
            ):
                if self._active_task_context is context:
                    self.reset_active_state()
                try:
                    get_session_registry().release_task_session(
                        context.task_id,
                        set_released_mode=context.status in (
                            BrowserTaskStateEnum.FAILED,
                            BrowserTaskStateEnum.CANCELLED,
                            BrowserTaskStateEnum.BLOCKED,
                        ),
                    )
                except Exception:
                    pass

    def _execute_task_loop_inner(
        self,
        context: BrowserTaskContext,
        max_steps: int = 15,
        cancellation_token: Optional[Any] = None,
        engine: Optional[Any] = None,
    ) -> BrowserTaskResult:
        with self._observation_lock:
            if self._active_observation_owner_task_id and self._active_observation_owner_task_id != context.task_id:
                self.invalidate_observation(reason="task_switch")
            self._active_task_context = context
            self._active_observation = context.last_observation
            self._active_observation_owner_task_id = context.task_id if context.last_observation is not None else None
        self._cancellation_token = cancellation_token

        session = get_session_registry().get_session_for_task(context.task_id)
        if not session:
            session = get_session_registry().create_session(
                task_id=context.task_id,
                session_id=context.browser_session_id,
            )

        # Determine target destination (explicit URL, known site alias, or platform discovery)
        from capabilities.browser.url_normalizer import (
            KNOWN_WEBSITES,
            extract_explicit_source_site,
            site_to_required_domain,
        )
        target_destination = context.variables.get("resolved_url") or context.variables.get("url")
        if not target_destination and context.platform_discovery:
            target_destination = context.platform_discovery.get("verified_url")

        explicit_site_hint = str(
            context.variables.get("source_constraint")
            or context.variables.get("site")
            or context.variables.get("platform")
            or extract_explicit_source_site(context.goal)
            or ""
        ).strip().lower()
        if not target_destination and explicit_site_hint in KNOWN_WEBSITES:
            target_destination = KNOWN_WEBSITES[explicit_site_hint]

        if not target_destination:
            m_url = re.search(r"https?://[^\s,)]+", context.goal)
            if m_url:
                target_destination = m_url.group(0).rstrip(".,;")
            else:
                m_domain = re.search(r"\b(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|edu|gov|io|co|ai)\b", context.goal, re.IGNORECASE)
                if m_domain:
                    target_destination = f"https://{m_domain.group(0)}"

        req_dom = site_to_required_domain(explicit_site_hint) if explicit_site_hint else ""
        if (
            req_dom
            and not (context.constraints or {}).get("required_domains")
            and (
                bool(context.variables.get("source_constraint"))
                or not target_destination
                or req_dom in str(target_destination).lower()
            )
        ):
            context.constraints["required_domains"] = [req_dom]

        # Determine whether execution is live against real browser or running under a test provider/substrate
        is_live_execution = self.observation_provider.is_live() and engine is None
        is_mocked_env = not is_live_execution

        if is_live_execution:
            from capabilities.browser.drivers.chrome_cdp_manager import BrowserSessionState, CDP_ENDPOINT
            from capabilities.browser.drivers.browser_lifecycle import (
                BrowserAttachmentPolicy,
                BrowserLifecycleManager,
            )
            from capabilities.browser.drivers.controller import BrowserController

            mgr = self._lifecycle_manager or BrowserLifecycleManager.get_instance()
            req_profile = context.profile_id or (context.constraints or {}).get("profile_id") or (context.variables or {}).get("profile_id")
            temporary_session = bool((context.constraints or {}).get("temporary_session") or (context.variables or {}).get("temporary_session"))
            chat_session_id = str((context.variables or {}).get("session_id") or "")
            require_account = bool((context.constraints or {}).get("require_account_profile") or (context.variables or {}).get("require_account_profile"))
            policy_raw = str((context.constraints or {}).get("attachment_policy") or (context.variables or {}).get("attachment_policy") or "").strip().upper()
            try:
                attach_policy = BrowserAttachmentPolicy(policy_raw) if policy_raw else BrowserAttachmentPolicy.REUSE_OR_LAUNCH_MANAGED
            except ValueError:
                attach_policy = BrowserAttachmentPolicy.REUSE_OR_LAUNCH_MANAGED

            outcome = mgr.ensure_browser_ready(
                requested_profile=req_profile,
                preferred_endpoint=CDP_ENDPOINT,
                policy=attach_policy,
                temporary_isolated=temporary_session,
                session_id=chat_session_id,
                task_id=context.task_id,
                require_account_profile=require_account,
            )

            if outcome.requires_profile_selection:
                reason = outcome.error or "Multiple eligible browser profiles exist; user selection required."
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, "Profile selection required")
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=reason)
                context.pending_user_action = {
                    "type": "profile_selection",
                    "reason": reason,
                    "candidate_profiles": list(outcome.candidate_profiles),
                    "pending_interaction_id": outcome.pending_interaction_id,
                    "milestone": context.current_milestone,
                }
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=reason,
                    data={
                        "waiting_for_user": True,
                        "profile_selection_required": True,
                        "candidate_profiles": list(outcome.candidate_profiles),
                        "pending_interaction_id": outcome.pending_interaction_id,
                        "task_id": context.task_id,
                    },
                    verified=False,
                    steps_executed=0,
                )

            if not outcome.success or not outcome.instance or not outcome.instance.cdp_endpoint:
                fail_msg = outcome.error or "NoUsableCDPSession"
                logger.error(f"[BROWSER_TASK] BrowserLifecycleManager failed: {fail_msg}")
                context.transition_to(BrowserTaskStateEnum.FAILED, reason="NoUsableCDPSession")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=f"Browser session error: {fail_msg}",
                    error="NoUsableCDPSession",
                    verified=False,
                    steps_executed=0,
                )

            inst = outcome.instance
            controller = BrowserController.get()
            if getattr(controller, "_started", False) and controller._cdp_url and controller._cdp_url != inst.cdp_endpoint:
                controller.stop()
            controller._last_selection_outcome = outcome
            controller._cdp_url = inst.cdp_endpoint
            controller._managed_instance_id = inst.instance_id
            controller._profile_id = inst.profile_id
            if not getattr(controller, "_started", False) or not controller.is_connected():
                started = controller.start(
                    requested_profile=inst.profile_id if inst.profile_id != "external_cdp" else None,
                    preferred_endpoint=inst.cdp_endpoint,
                )
                if not started:
                    logger.error(f"[BROWSER_TASK] Playwright failed to connect to Chrome CDP on {inst.cdp_endpoint}.")
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason="NoUsableCDPSession")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=f"Browser session error: Playwright failed to connect to {inst.cdp_endpoint}",
                        error="NoUsableCDPSession",
                        verified=False,
                        steps_executed=0,
                    )

            session.browser = controller._browser
            session.browser_context = controller._context
            session.cdp_endpoint = inst.cdp_endpoint
            session.browser_instance_id = inst.instance_id
            session.sam_owned_process = inst.sam_owned_process
            session.profile_id = inst.profile_id
            session.browser_session_state = BrowserSessionState.CONNECTED
            context.profile_id = inst.profile_id
            context.context_id = inst.instance_id or context.context_id
            context.variables["browser_selection"] = {
                "mode": getattr(outcome, "mode", ""),
                "profile_id": inst.profile_id,
                "sam_owned_process": inst.sam_owned_process,
                "cdp_endpoint": inst.cdp_endpoint,
                "instance_id": inst.instance_id,
                "rejected_attachments": list(getattr(outcome, "rejected_attachments", None) or []),
            }
            logger.info(f"[BROWSER_SESSION] attached session_id={session.session_id} profile={inst.profile_id} endpoint={inst.cdp_endpoint}")

            def _resolve_page():
                prefers_open = bool((context.variables or {}).get("reuse_open_page") or (context.variables or {}).get("prefers_open_page"))
                req_doms = [str(d).lower() for d in ((context.constraints or {}).get("required_domains") or []) if d]
                if prefers_open and controller._context:
                    try:
                        for pg in reversed(list(controller._context.pages)):
                            pg_url = str(getattr(pg, "url", "") or "").lower()
                            if target_destination and pg_url.startswith(str(target_destination).rstrip("/").lower()):
                                return pg
                            if req_doms and any(dom in pg_url for dom in req_doms) and "wikipedia.org/wiki/" in pg_url:
                                return pg
                    except Exception:
                        pass
                return controller._get_active_page(tab_id=context.active_tab_id)

            real_page = controller.run_on_thread(_resolve_page)
            if real_page is None:
                def _new_page():
                    return controller._context.new_page() if controller._context else None
                real_page = controller.run_on_thread(_new_page)

            tab_id = context.active_tab_id or f"tab_{context.task_id[:8]}"
            session.register_page(real_page, tab_id=tab_id, set_active=True)
            context.active_tab_id = tab_id

            if not getattr(inst, "headless", False):
                try:
                    from capabilities.browser.drivers.browser_lifecycle import focus_managed_browser_window
                    fg_res = focus_managed_browser_window(
                        instance_id=inst.instance_id,
                        pid=inst.pid,
                        page=real_page,
                        controller=controller,
                    )
                    context.variables["foreground_verification"] = fg_res
                except Exception:
                    pass

            # WP0 Fail-Closed Security Gate: live execution MUST have trusted ToolCallingLayer + authorities
            # before any navigation, observation, or page primitive is invoked.
            try:
                self._assert_live_authority(context)
            except SecurityMissingAuthorityError as sec_err:
                logger.error(f"[BROWSER_SECURITY] {sec_err}")
                context.transition_to(BrowserTaskStateEnum.FAILED, reason="SecurityMissingAuthorityError")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=str(sec_err),
                    error="SecurityMissingAuthorityError",
                    verified=False,
                    steps_executed=0,
                )

            fence_err = self._check_parent_plan_fence(context)
            if fence_err:
                context.transition_to(BrowserTaskStateEnum.CANCELLED, reason=f"PLAN_FENCED_OR_SUPERSEDED: {fence_err}")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=f"Execution fenced by plan supersession: {fence_err}",
                    error="PLAN_FENCED_OR_SUPERSEDED",
                    verified=False,
                    steps_executed=0,
                )
        else:
            if not session.active_tab_id:
                tab_id = context.active_tab_id or f"tab_{context.task_id[:8]}"
                session.register_page(engine or getattr(self, "_mock_page", None) or self, tab_id=tab_id, set_active=True)
                context.active_tab_id = tab_id

        # Initial Navigation Lifecycle if target destination present and unverified
        if is_mocked_env:
            test_url = getattr(self.observation_provider, "_url", "") or target_destination or "about:blank"
            test_title = getattr(self.observation_provider, "_title", "") or "Mock Page"
            context.destination_verification = {
                "verified": True,
                "target_url": test_url,
                "actual_url": test_url,
                "page_identity": test_title,
            }
            if (context.variables or {}).get("goal_type") == "navigate" and list(getattr(context, "pending_milestones", None) or []) == ["NAVIGATE"]:
                obs = self.observe(context=context, step=1, engine=engine)
                context.verified_completed_operations.append(
                    {"step": 0, "action": "navigate", "url": obs.url or test_url, "verified": True}
                )
                self._create_checkpoint(context, f"Destination established: {obs.url or test_url}")
                context.advance_milestone()
                if context.status == BrowserTaskStateEnum.PLANNING:
                    context.transition_to(BrowserTaskStateEnum.OBSERVING, reason="Observed navigated destination")
                if context.status == BrowserTaskStateEnum.OBSERVING:
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT, reason="Direct navigation verified")
                context.transition_to(BrowserTaskStateEnum.SUCCEEDED, reason="Destination verified")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=f"Opened and verified {obs.url or test_url}",
                    verified=True,
                    url=obs.url or test_url,
                    title=obs.title or test_title,
                    steps_executed=1,
                    data={
                        "actual_url": obs.url or test_url,
                        "title": obs.title or test_title,
                        "excerpt": redact_browser_text((obs.visible_text_summary or "")[:400]),
                        "browser_session_id": context.browser_session_id,
                        "tab_id": context.active_tab_id,
                        "profile_id": context.profile_id,
                        "procedural_learning_allowed": True,
                    },
                )
        elif target_destination and (not context.destination_verification or not context.destination_verification.get("verified")):
            nav_lifecycle = get_navigation_lifecycle()
            nav_ok, nav_obs, dest_verif = nav_lifecycle.execute(
                context=context,
                session=session,
                target_url=target_destination,
                engine=engine or self,
                expected_platform=context.variables.get("platform") or context.variables.get("site"),
                reuse_if_on_target=bool((context.variables or {}).get("reuse_open_page") or (context.variables or {}).get("prefers_open_page")),
            )
            if nav_ok:
                if not any(
                    op.get("action") == "navigate" and op.get("url") == dest_verif.actual_url
                    for op in context.verified_completed_operations
                ):
                    context.verified_completed_operations.append(
                        {"step": 0, "action": "navigate", "url": dest_verif.actual_url, "verified": True}
                    )
                self._create_checkpoint(context, f"Destination established: {dest_verif.actual_url}")
                g_type = (context.variables or {}).get("goal_type")
                ms_list = list(getattr(context, "pending_milestones", None) or [])
                is_direct_nav = (g_type == "navigate" and ms_list == ["NAVIGATE"])
                is_direct_search = (
                    g_type == "search"
                    and ms_list == ["SEARCH"]
                    and not (context.variables or {}).get("origin")
                    and not (context.variables or {}).get("destination")
                    and bool((context.variables or {}).get("query"))
                )
                if is_direct_nav or is_direct_search:
                    op_name = "navigate" if is_direct_nav else "search"
                    context.verified_completed_operations.append(
                        {"step": 0, "action": op_name, "url": dest_verif.actual_url, "verified": True}
                    )
                    context.advance_milestone()
                    if context.status == BrowserTaskStateEnum.PLANNING:
                        context.transition_to(BrowserTaskStateEnum.OBSERVING, reason="Observed navigated destination")
                    if context.status == BrowserTaskStateEnum.OBSERVING:
                        context.transition_to(BrowserTaskStateEnum.CHECKPOINT, reason="Direct navigation verified")
                    context.transition_to(BrowserTaskStateEnum.SUCCEEDED, reason=dest_verif.reason or "Destination verified")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=f"Opened and verified {dest_verif.actual_url}" if is_direct_nav else f"Searched and verified {dest_verif.actual_url}",
                        verified=True,
                        url=dest_verif.actual_url,
                        title=nav_obs.title,
                        steps_executed=1,
                        data={
                            "actual_url": dest_verif.actual_url,
                            "title": nav_obs.title,
                            "excerpt": redact_browser_text((nav_obs.visible_text_summary or "")[:400]),
                            "browser_session_id": context.browser_session_id,
                            "tab_id": context.active_tab_id,
                            "profile_id": context.profile_id,
                            "browser_selection": context.variables.get("browser_selection"),
                            "procedural_learning_allowed": True,
                        },
                    )
                self.state_store.save_browser_task_context(context)
            else:
                logger.warning(f"[BROWSER_TASK] Destination verification failed: {dest_verif.reason}")
                if (context.variables or {}).get("goal_type") == "navigate" and list(getattr(context, "pending_milestones", None) or []) == ["NAVIGATE"]:
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason=dest_verif.reason or "DestinationVerificationFailed")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=dest_verif.reason or f"Failed to verify destination '{target_destination}'",
                        error=dest_verif.status or "DestinationVerificationFailed",
                        verified=False,
                        steps_executed=1,
                        data={
                            "target_url": target_destination,
                            "actual_url": dest_verif.actual_url,
                            "browser_selection": context.variables.get("browser_selection"),
                        },
                    )
        elif not target_destination and not context.platform_discovery:
            # Check for explicit platform discovery intent in goal (never treat month names / temporal tokens as platform names!)
            _NON_PLATFORM_WORDS = {
                "google", "chrome", "browser", "internet", "bus", "flight", "ticket",
                "today", "tomorrow", "yesterday", "next", "this", "that", "here", "there",
                "january", "february", "march", "april", "may", "june",
                "july", "august", "september", "october", "november", "december",
                "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
                "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
            }
            platform_candidate = (
                extract_explicit_source_site(context.goal)
                or context.variables.get("platform")
                or context.variables.get("site")
            )
            if not platform_candidate:
                m_platform = re.search(
                    r"(?:open|via|using|book\s+(?:a\s+)?(?:bus|ticket|movie|flight)\s+on)\s+([A-Za-z][A-Za-z0-9.-]{2,})",
                    context.goal,
                    re.IGNORECASE,
                )
                if m_platform:
                    cand_val = m_platform.group(1).strip()
                    if cand_val.lower() not in _NON_PLATFORM_WORDS and not cand_val.isdigit():
                        platform_candidate = cand_val
            if platform_candidate and str(platform_candidate).lower() not in _NON_PLATFORM_WORDS:
                disco = get_platform_discovery()
                disco_res = disco.discover(platform_candidate, engine=engine or self)
                if disco_res.is_verified:
                    context.platform_discovery = {
                        "requested_platform": platform_candidate,
                        "discovery_query": disco_res.candidate_chosen.title if disco_res.candidate_chosen else platform_candidate,
                        "selected_result": disco_res.candidate_chosen.to_dict() if disco_res.candidate_chosen else {},
                        "verified_url": disco_res.url,
                        "verified_domain": disco_res.domain,
                        "page_identity": disco_res.title,
                        "active_tab_id": session.active_tab_id,
                    }
                    nav_lifecycle = get_navigation_lifecycle()
                    nav_ok, nav_obs, dest_verif = nav_lifecycle.execute(
                        context=context,
                        session=session,
                        target_url=disco_res.url,
                        engine=engine or self,
                        expected_platform=platform_candidate,
                    )
                    self._create_checkpoint(context, f"Platform discovery verified: {disco_res.url}")
                    self.state_store.save_browser_task_context(context)

        budgets = dict(getattr(context, "budgets", {}) or {})
        step = int(budgets.get("actions_used", 0) or context.attempt_count or 0)
        max_actions_budget = int(budgets.get("max_actions", 25))
        effective_max_steps = min(max_actions_budget, step + max_steps)
        last_obs: Optional[BrowserObservation] = None
        last_milestone_seen = context.current_milestone
        last_constraint_version_seen = int(getattr(context, "constraint_version", 1))
        cached_page_type = ""
        cached_at_ts = 0.0
        cached_prefs: Dict[str, Any] = {}
        cached_proc_mems: List[Dict[str, Any]] = []
        last_action_sig: Optional[Tuple[str, str, str]] = None
        loop_start_ts = time.monotonic()
        prior_elapsed_sec = float(budgets.get("elapsed_sec", 0.0) or 0.0)
        raw_max_elapsed = float(budgets.get("max_elapsed_sec", 180.0))
        step_timeout_var = (context.variables or {}).get("step_timeout_s") or (context.variables or {}).get("execution_timeout_s")
        if step_timeout_var is not None:
            try:
                max_elapsed_sec = min(raw_max_elapsed, max(25.0, float(step_timeout_var) - 10.0))
            except Exception:
                max_elapsed_sec = raw_max_elapsed
        else:
            max_elapsed_sec = raw_max_elapsed
        max_no_progress = int(budgets.get("max_no_progress", 3))
        max_model_calls = int(budgets.get("max_model_calls", 25))
        max_recoveries = int(budgets.get("max_recoveries", 5))
        logger.info(f"[BROWSER_LOOP] TASK_STARTED task_id={context.task_id} goal='{context.goal}' milestones={context.pending_milestones}")
        self._ensure_visualization_ready(context, engine=engine)
        self._emit_visualization(context, state_name="THINKING", engine=engine, status="executing")

        while step < effective_max_steps and context.status not in (
            BrowserTaskStateEnum.SUCCEEDED,
            BrowserTaskStateEnum.FAILED,
            BrowserTaskStateEnum.CANCELLED,
            BrowserTaskStateEnum.WAITING_FOR_USER,
            BrowserTaskStateEnum.BLOCKED,
        ):
            cur_elapsed = prior_elapsed_sec + (time.monotonic() - loop_start_ts)
            context.budgets["elapsed_sec"] = round(cur_elapsed, 2)
            if cur_elapsed > max_elapsed_sec:
                logger.warning(f"[BROWSER_BUDGET] Elapsed budget exceeded ({max_elapsed_sec:.1f}s) for task {context.task_id}")
                return self._deliver_partial_or_terminal(
                    context=context,
                    step=step,
                    err_code="BudgetExceeded: elapsed_time",
                    summary_prefix=f"Elapsed budget ({max_elapsed_sec:.0f}s) reached",
                    obs=last_obs,
                    engine=engine,
                )

            step += 1
            context.attempt_count = step
            context.budgets["actions_used"] = int(context.budgets.get("actions_used", 0)) + 1

            # 1. Cancellation, Safety Stop/Takeover & Plan Supersession checks before observe/decide/act
            try:
                from security.safety_controller import get_safety_controller
                _sc_loop = get_safety_controller()
                _sc_auth = _sc_loop.authorize_dispatch(
                    task_id=context.task_id,
                    is_foreground_gui=True,
                )
                if not _sc_auth.allowed:
                    if _sc_auth.is_emergency_stop:
                        context.transition_to(BrowserTaskStateEnum.CANCELLED, reason=_sc_auth.reason or "Emergency stop latched")
                        self.state_store.save_browser_task_context(context)
                        return BrowserTaskResult(
                            summary="Browser task cancelled by emergency stop",
                            error=_sc_auth.error_code or "EMERGENCY_STOP_BLOCKED",
                            verified=False,
                            steps_executed=step,
                        )
                    context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=_sc_auth.reason or "User takeover detected")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary="Browser task yielded to user takeover",
                        error=_sc_auth.error_code or "USER_TAKEOVER_ACTIVE",
                        data={"waiting_for_user": True, "takeover": True, "task_id": context.task_id},
                        verified=False,
                        steps_executed=step,
                    )
            except ImportError:
                pass
            if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                logger.info(f"[BROWSER_TASK] Task {context.task_id} cancelled by token.")
                context.transition_to(BrowserTaskStateEnum.CANCELLED, reason="Cancelled by token")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary="Task cancelled by user",
                    error="CancelledError",
                    verified=False,
                    steps_executed=step,
                )
            fence_err = self._check_parent_plan_fence(context)
            if fence_err:
                context.transition_to(BrowserTaskStateEnum.CANCELLED, reason=f"PLAN_FENCED_OR_SUPERSEDED: {fence_err}")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=f"Execution fenced by plan supersession: {fence_err}",
                    error="PLAN_FENCED_OR_SUPERSEDED",
                    verified=False,
                    steps_executed=step,
                )

            # 2. OBSERVE (reuse verified post-action obs when live & fresh; invalidate on nav/recovery/pending-suggestions/document shift)
            if context.status != BrowserTaskStateEnum.OBSERVING:
                context.transition_to(BrowserTaskStateEnum.OBSERVING)
            _af_slot_cur = str(getattr(context, "active_field_slot", "") or "")
            _af_lc_cur = str(((getattr(context, "field_states", None) or {}).get(_af_slot_cur) or {}).get("lifecycle_state") or "")
            can_reuse_post = bool(
                last_obs is not None
                and engine is None
                and self.observation_provider.is_live()
                and not getattr(context, "_force_fresh_observe", False)
                and not bool((context.recovery_state or {}).get("in_recovery"))
                and _af_lc_cur not in ("PENDING_SUGGESTIONS", "SELECTED_AWAITING_VERIFICATION")
                and (time.time() - float(getattr(last_obs, "timestamp", 0.0) or 0.0)) <= 4.0
                and str(getattr(last_obs, "url", "") or "") == str(context.current_url or "")
                and str(getattr(last_obs, "tab_id", "") or context.active_tab_id or "") == str(context.active_tab_id or "")
                and not (isinstance(last_action_sig, tuple) and last_action_sig[0] in ("navigate", "refresh", "go_back", "switch_tab", "wait"))
            )
            if can_reuse_post:
                try:
                    live_pg_u = str(getattr(session.get_active_page(), "url", "") or "") if session and hasattr(session, "get_active_page") else ""
                    if live_pg_u and live_pg_u != str(getattr(last_obs, "url", "") or ""):
                        can_reuse_post = False
                except Exception:
                    can_reuse_post = False
            if can_reuse_post and last_obs is not None:
                obs = last_obs
                prev_obs_id_reuse = str(getattr(obs, "observation_id", "") or "")
                new_obs_id = f"obs_{step}"
                old_obs_prefix = f"{prev_obs_id_reuse}_"
                obs.observation_id = new_obs_id
                try:
                    from capabilities.browser.drivers.playwright_aria_adapter import get_aria_snapshot_registry
                    get_aria_snapshot_registry().alias_reused_observation(
                        old_obs_id=prev_obs_id_reuse,
                        new_obs_id=new_obs_id,
                        browser_session_id=str(getattr(obs, "browser_session_id", "") or getattr(context, "browser_session_id", "") or ""),
                    )
                except Exception:
                    pass
                remapped_new: List[str] = []
                for el in (getattr(obs, "interactive_elements", None) or []):
                    eid_old = str(getattr(el, "element_id", "") or "")
                    if old_obs_prefix and eid_old.startswith(old_obs_prefix):
                        el.element_id = f"{new_obs_id}_{eid_old[len(old_obs_prefix):]}"
                    elif not eid_old.startswith(f"{new_obs_id}_"):
                        tail = eid_old.split("_e")[-1] if "_e" in eid_old else eid_old
                        el.element_id = f"{new_obs_id}_e{tail}" if tail.isdigit() else f"{new_obs_id}_{tail}"
                    po_old = str(getattr(el, "portal_owner_id", "") or "")
                    if po_old and old_obs_prefix and po_old.startswith(old_obs_prefix):
                        el.portal_owner_id = f"{new_obs_id}_{po_old[len(old_obs_prefix):]}"
                    el.observation_id = new_obs_id
                    if getattr(el, "is_new", False):
                        remapped_new.append(el.element_id)
                obs.new_element_ids = remapped_new
                try:
                    from capabilities.browser.drivers.dom_analyzer import compute_element_fingerprint
                    all_fps_r = getattr(getattr(obs, "semantic_dom", None), "_all_element_fingerprints", None)
                    context._prev_element_fingerprints = set(all_fps_r) if all_fps_r else {
                        compute_element_fingerprint(el) for el in (obs.interactive_elements or [])
                    }
                except Exception:
                    pass
                context.last_observation_summary = redact_browser_text(obs.visible_text_summary[:200])
                if hasattr(self, "set_active_observation"):
                    self.set_active_observation(obs, context=context)
                context.last_observation = obs
                logger.info(f"[BROWSER_LOOP] OBSERVE_REUSED step={step} obs_id={obs.observation_id}")
            else:
                setattr(context, "_force_fresh_observe", False)
                obs = self.observe(context=context, step=step, engine=engine)
                logger.info(f"[BROWSER_LOOP] OBSERVE step={step} obs_id={obs.observation_id}")
            logger.info(
                f"[BROWSER_LOOP] OBSERVATION step={step} obs_id={obs.observation_id} "
                f"page_identity={obs.page_identity} fingerprint={obs.fingerprint} "
                f"page_type={obs.page_type} elements={len(obs.interactive_elements)} "
                f"url='{obs.url}' title='{obs.title}'"
            )

            # Fast CAPTCHA / anti-bot gate: pause/block honestly without bypass or fake results
            html_chk = ""
            if self.observation_provider.is_live() or engine is not None:
                try:
                    html_chk, _, _ = self._get_page_content(engine, context=context)
                except Exception:
                    html_chk = ""
            chal_cat, block_msg = self._classify_challenge_or_block(obs, html_chk)
            # Phase V2 Readiness: Selective adaptive observation & corroboration behind flag (OFF by default)
            _step_obs_rep = None
            _step_triage = None
            try:
                from config.settings import is_adaptive_scene_enforcement_enabled
                if is_adaptive_scene_enforcement_enabled():
                    _step_obs_rep, _step_triage, _ho_res = self._run_adaptive_observation_step(
                        context=context,
                        obs=obs,
                        session=session,
                        step=step,
                        engine=engine,
                        deterministic_handoff_known=bool(block_msg and chal_cat in ("CAPTCHA", "AUTH")),
                        cancellation_token=cancellation_token,
                    )
                    if _ho_res is not None:
                        return _ho_res
            except Exception as _ad_err:
                logger.debug(f"[BROWSER_ADAPTIVE] Observation step skipped safely: {_ad_err}")
            if block_msg and chal_cat in ("CAPTCHA", "AUTH"):
                logger.warning(f"[BROWSER_SAFETY] {block_msg}")
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, block_msg)
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=block_msg)
                p_type = "captcha_verification" if chal_cat == "CAPTCHA" else "auth_required"
                q_type = "HUMAN_VERIFICATION" if chal_cat == "CAPTCHA" else "AUTH_REQUIRED"
                pi_id = self._register_browser_intervention(
                    context=context,
                    obs=obs,
                    question_type=q_type,
                    reason=f"{block_msg}. Please complete verification in Chrome, then click Completed & Resume.",
                )
                fg_verif: Dict[str, Any] = {}
                if self.observation_provider.is_live() and engine is None:
                    try:
                        from capabilities.browser.drivers.browser_lifecycle import focus_managed_browser_window
                        from capabilities.browser.drivers.controller import BrowserController
                        ctrl = BrowserController.get()
                        active_pg = session.get_active_page() if hasattr(session, "get_active_page") else None
                        fg_verif = focus_managed_browser_window(
                            instance_id=context.context_id,
                            page=active_pg,
                            controller=ctrl,
                        )
                    except Exception:
                        fg_verif = {}
                context.pending_user_action = {
                    "type": p_type,
                    "challenge_category": chal_cat,
                    "reason": block_msg,
                    "url": obs.url,
                    "title": obs.title,
                    "instance_id": context.context_id or "",
                    "profile_id": context.profile_id or "",
                    "tab_id": context.active_tab_id or "",
                    "parent_task_id": str((context.variables or {}).get("parent_task_id") or ""),
                    "scheduler_step_id": str((context.variables or {}).get("scheduler_step_id") or ""),
                    "interaction_id": pi_id,
                    "foreground_verification": fg_verif,
                }
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=block_msg,
                    error=None,
                    data={
                        "waiting_for_user": True,
                        "captcha_required": chal_cat == "CAPTCHA",
                        "auth_required": chal_cat == "AUTH",
                        "interaction_id": pi_id,
                        "browser_task_id": context.task_id,
                        "task_id": context.task_id,
                        "url": obs.url,
                        "title": obs.title,
                        "foreground_verification": fg_verif,
                    },
                    url=obs.url,
                    title=obs.title,
                    verified=False,
                    steps_executed=step,
                )
            if block_msg:
                logger.warning(f"[BROWSER_SAFETY] {block_msg}")
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, block_msg)
                context.transition_to(BrowserTaskStateEnum.BLOCKED, reason=block_msg)
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=block_msg,
                    error="TaskBlockedError",
                    data={"blocked": True, "url": obs.url, "title": obs.title},
                    url=obs.url,
                    title=obs.title,
                    verified=False,
                    steps_executed=step,
                )

            # Check Playwright native dialog / filechooser safety interruptions (WP4)
            req_user_dlgs = [
                d for d in (getattr(obs, "dialogs", None) or [])
                if isinstance(d, dict) and d.get("requires_user") and not d.get("surfaced")
            ]
            if req_user_dlgs:
                first_dlg = req_user_dlgs[0]
                dlg_kind = str(first_dlg.get("type") or "dialog")
                dlg_msg = str(first_dlg.get("message") or first_dlg.get("text") or dlg_kind)[:180]
                first_dlg["surfaced"] = True
                # Mark on underlying page log so resumption doesn't re-trigger the exact same historical prompt
                try:
                    pg = session.get_active_page() if session else None
                    if pg is not None and isinstance(getattr(pg, "_sam_native_dialogs", None), list):
                        for raw_d in pg._sam_native_dialogs:
                            if isinstance(raw_d, dict) and raw_d.get("requires_user"):
                                raw_d["requires_user"] = False
                                raw_d["surfaced"] = True
                except Exception:
                    pass
                prompt_reason = (
                    f"File upload / file chooser blocked pending user authorization: {dlg_msg}"
                    if dlg_kind == "filechooser"
                    else f"Native browser '{dlg_kind}' dialog intercepted and safely dismissed ({dlg_msg}). User authorization required."
                )
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, prompt_reason)
                session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
                context.page_interaction_mode = PageInteractionMode.USER_REQUIRED.value
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=prompt_reason)
                pi_id = self._register_browser_intervention(
                    context=context,
                    obs=obs,
                    question_type="HUMAN_VERIFICATION",
                    reason=prompt_reason,
                )
                context.pending_user_action = {
                    "type": "native_dialog_authorization" if dlg_kind != "filechooser" else "file_upload_authorization",
                    "dialog_type": dlg_kind,
                    "reason": prompt_reason,
                    "interaction_id": pi_id,
                    "task_id": context.task_id,
                }
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=prompt_reason,
                    data={
                        "waiting_for_user": True,
                        "dialog_type": dlg_kind,
                        "interaction_id": pi_id,
                        "task_id": context.task_id,
                        "url": obs.url,
                        "title": obs.title,
                    },
                    url=obs.url,
                    title=obs.title,
                    verified=False,
                    steps_executed=step,
                )

            # Contextual follow-up provenance linkage (WP1/WP6): seed prior verified facts reference on matching live URL
            if (
                context.variables.get("contextual_browser_followup")
                and context.variables.get("resolved_task_id")
                and not context.variables.get("_prior_task_facts_checked")
            ):
                context.variables["_prior_task_facts_checked"] = True
                try:
                    prior_ctx = self.state_store.get_browser_task_context(str(context.variables["resolved_task_id"]))
                    if prior_ctx and getattr(prior_ctx, "collected_facts", None):
                        context.variables["reused_prior_task_id"] = prior_ctx.task_id
                        context.variables["prior_verified_facts_count"] = len(prior_ctx.collected_facts)
                except Exception:
                    pass

            # WP3: Bounded off-domain navigation recovery back to latest verified in-domain checkpoint
            req_domains_live = [
                re.sub(r"^www\.", "", str(d).strip().lower())
                for d in ((context.constraints or {}).get("required_domains") or (context.variables or {}).get("required_domains") or [])
                if str(d).strip()
            ]
            obs_url_low = str(obs.url or "").strip().lower()
            off_domain_rec_count = int((context.recovery_state or {}).get("off_domain_recoveries", 0))
            if (
                req_domains_live
                and obs_url_low.startswith(("http://", "https://"))
                and not any(dom in obs_url_low for dom in req_domains_live)
            ):
                in_domain_target = ""
                for cp in reversed(list(getattr(context, "checkpoints", None) or [])):
                    cp_u = str((cp.get("current_url") if isinstance(cp, dict) else getattr(cp, "current_url", "")) or "").strip()
                    if cp_u.lower().startswith(("http://", "https://")) and any(dom in cp_u.lower() for dom in req_domains_live):
                        in_domain_target = cp_u
                        break
                if not in_domain_target:
                    for cf in reversed(list(getattr(context, "collected_facts", None) or [])):
                        cf_u = str((cf or {}).get("source_url") or "").strip()
                        if cf_u.lower().startswith(("http://", "https://")) and any(dom in cf_u.lower() for dom in req_domains_live):
                            in_domain_target = cf_u
                            break
                if not in_domain_target:
                    for op in reversed(list(getattr(context, "verified_completed_operations", None) or [])):
                        op_u = str((op or {}).get("url") or "").strip()
                        if op_u.lower().startswith(("http://", "https://")) and any(dom in op_u.lower() for dom in req_domains_live):
                            in_domain_target = op_u
                            break
                had_prior_in_domain = bool(in_domain_target)
                if not in_domain_target:
                    for vk in ("resolved_url", "url", "target_url"):
                        res_u = str((context.variables or {}).get(vk) or "").strip()
                        if res_u.lower().startswith(("http://", "https://")) and any(dom in res_u.lower() for dom in req_domains_live):
                            in_domain_target = res_u
                            had_prior_in_domain = True
                            break
                    if not in_domain_target and not is_mocked_env:
                        dom_fb = req_domains_live[0]
                        if not re.match(r"^\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?$", dom_fb):
                            in_domain_target = f"https://www.{dom_fb}"

                if (had_prior_in_domain or not is_mocked_env) and off_domain_rec_count < 2 and in_domain_target and in_domain_target.lower() != obs_url_low:
                    context.recovery_state["off_domain_recoveries"] = off_domain_rec_count + 1
                    context.failed_strategies.append({
                        "step": step,
                        "action": "off_domain_navigation",
                        "off_domain_url": obs.url,
                        "recovered_to": in_domain_target,
                        "reason": f"Observed off-domain URL '{obs.url}' violates required domains {req_domains_live}",
                    })
                    logger.warning(
                        f"[BROWSER_RECOVERY] Off-domain drift detected ({obs.url} not in {req_domains_live}); "
                        f"recovering to '{in_domain_target}' (#{off_domain_rec_count + 1})"
                    )
                    rec_nav = BrowserAction(
                        action=BrowserActionType.NAVIGATE,
                        target=in_domain_target,
                        observation_id=obs.observation_id,
                    )
                    rec_val = self.validator.validate_action(rec_nav, obs, context)
                    if rec_val.is_valid:
                        context.transition_to(BrowserTaskStateEnum.DECIDING, reason="Off-domain recovery navigation")
                        context.transition_to(BrowserTaskStateEnum.ACTING)
                        self.set_active_observation(obs, context=context)
                        rec_res = self._execute_action(rec_nav, obs, engine, context=context)
                        context.record_action({
                            "action": BrowserActionType.NAVIGATE.value,
                            "target": in_domain_target,
                            "recovery": "navigate_to_checkpoint",
                            "success": bool(getattr(rec_res, "success", False)),
                            "timestamp": time.time(),
                        })
                        context.transition_to(BrowserTaskStateEnum.VERIFYING, reason="Verify off-domain recovery")
                        if getattr(rec_res, "success", False):
                            context.current_url = in_domain_target
                            context.transition_to(BrowserTaskStateEnum.OBSERVING)
                            last_obs = obs
                            self.state_store.save_browser_task_context(context)
                            continue
                        context.transition_to(BrowserTaskStateEnum.OBSERVING)

            # Static readable-article fast completion when no interactive controls/forms/dialogs exist
            has_goal_extraction = bool(
                (context.constraints or {}).get("deliverables")
                or (context.constraints or {}).get("required_fragments")
                or (context.variables or {}).get("query")
            )
            if (
                context.current_milestone == "INTERACT"
                and has_goal_extraction
                and not obs.interactive_elements
                and not getattr(obs, "forms", None)
                and not getattr(obs, "dialogs", None)
                and len(str(obs.visible_text_summary or "").strip()) >= 30
            ):
                ev_static = self._extract_grounded_page_evidence(context, obs, engine=engine)
                crit_static, _ = self._evaluate_goal_completion_criteria(context, obs, ev_static)
                if crit_static:
                    return self._build_grounded_completion(
                        context,
                        obs,
                        step,
                        engine=engine,
                        reason=f"Readable DOM evidence verified on {obs.url}",
                    )

            # Fast milestone check: did external navigation or user action already fulfill milestone?
            reopen_op_floor = int((context.recovery_state or {}).get("interact_reopened_op_count", -1))
            skip_interact_advance = (
                context.current_milestone == "INTERACT"
                and reopen_op_floor >= 0
                and len(context.verified_completed_operations) <= reopen_op_floor
            )
            if context.current_milestone and not skip_interact_advance:
                from config.settings import is_adaptive_scene_enforcement_enabled
                if is_adaptive_scene_enforcement_enabled():
                    _v_obs_rep = _step_obs_rep
                    if _v_obs_rep is None:
                        try:
                            _v_pg = session.get_active_page() if hasattr(session, "get_active_page") else None
                            if _v_pg is not None and hasattr(_v_pg, "evaluate"):
                                from capabilities.browser.obstruction_detector import inspect_page_obstructions
                                _v_obs_rep = inspect_page_obstructions(_v_pg)
                        except Exception:
                            _v_obs_rep = None
                    _g_kind = "extraction_only" if bool((context.constraints or {}).get("extraction_only")) else "visible_access"
                    is_milestone_done, m_reason, _ = BrowserVerifier.verify_milestone_goal_aware(
                        context.current_milestone,
                        obs,
                        context,
                        goal_kind=_g_kind,
                        obstruction=_v_obs_rep,
                        triage=_step_triage,
                        has_uncertain_consequential=bool(getattr(context, "uncertain_operations", None)),
                    )
                else:
                    is_milestone_done, m_reason, _ = BrowserVerifier.verify_milestone(context.current_milestone, obs, context)
                if is_milestone_done and context.current_milestone == "INTERACT" and has_goal_extraction:
                    ev_chk = self._extract_grounded_page_evidence(context, obs, engine=engine)
                    crit_chk, _ = self._evaluate_goal_completion_criteria(context, obs, ev_chk)
                    if not crit_chk:
                        is_milestone_done = False
                if is_milestone_done:
                    logger.info(f"[BROWSER_LOOP] MILESTONE_VERIFIED milestone='{context.current_milestone}' msg='{m_reason}'")
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, m_reason)
                    logger.info(f"[BROWSER_LOOP] CHECKPOINT task_id={context.task_id} milestone='{context.current_milestone}'")
                    context.advance_milestone()
                    self.state_store.save_browser_task_context(context)
                    if not context.current_milestone or (context.current_milestone == "CONFIRMATION" and obs.page_type == "confirmation"):
                        ev_pre = self._extract_grounded_page_evidence(context, obs, engine=engine)
                        crit_ok, crit_msg = self._evaluate_goal_completion_criteria(context, obs, ev_pre)
                        open_debt_pre = [d for d in (getattr(context, "verification_debt", []) or []) if isinstance(d, dict) and not d.get("resolved")]
                        if crit_ok and not open_debt_pre:
                            return self._build_grounded_completion(context, obs, step, engine=engine, reason=m_reason)
                        logger.warning(f"[BROWSER_VERIFY] Goal criteria incomplete at milestone advance: {crit_msg}")
                        context.pending_milestones.append("INTERACT")
                        context.current_milestone = "INTERACT"
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    continue

            # 2. CONTEXT (need-based + milestone memory retrieval; zero redundant per-step embedding spam)
            need_memory_refresh, refresh_reason = self.context_builder.need_based_retrieval_reason(
                context,
                obs,
                step=step,
                last_milestone=last_milestone_seen,
                constraint_version_seen=last_constraint_version_seen,
                cached_page_type=cached_page_type,
                cached_at_ts=cached_at_ts,
            )
            last_milestone_seen = context.current_milestone
            last_constraint_version_seen = int(getattr(context, "constraint_version", 1))
            try:
                decision_ctx = self.context_builder.build(
                    context,
                    obs,
                    retrieve_relevant_memories=need_memory_refresh,
                    cached_preferences=cached_prefs,
                    cached_procedural_memories=cached_proc_mems,
                )
            except TypeError:
                decision_ctx = self.context_builder.build(context, obs)
            if need_memory_refresh:
                cached_prefs = dict(getattr(decision_ctx, "user_preferences", {}) or {})
                cached_proc_mems = list(getattr(decision_ctx, "procedural_memories", []) or [])
                cached_page_type = str(obs.page_type or "")
                cached_at_ts = time.time()
                logger.info(f"[BROWSER_LOOP] MEMORY_REFRESH step={step} reason={refresh_reason}")
            logger.info(f"[BROWSER_LOOP] CONTEXT step={step} milestone={context.current_milestone}")
            logger.info(f"[BROWSER_LOOP] CONTEXT_BUILT step={step} milestone={context.current_milestone}")

            # 3. DECIDE (enforce model call budget & track normalized observation fingerprint history)
            norm_fp = f"{obs.page_type}:{obs.fingerprint}"
            context.normalized_state_history.append(norm_fp)
            if len(context.normalized_state_history) > 12:
                context.normalized_state_history.pop(0)

            if int(context.budgets.get("model_calls_used", 0)) >= max_model_calls:
                logger.warning(f"[BROWSER_BUDGET] Max model calls exceeded ({max_model_calls}) for {context.task_id}")
                return self._deliver_partial_or_terminal(
                    context=context,
                    step=step,
                    err_code="BudgetExceeded: max_model_calls",
                    summary_prefix=f"Model call budget ({max_model_calls}) reached",
                    obs=obs,
                    engine=engine,
                )

            logger.info(f"[BROWSER_LOOP] DECISION_REQUEST step={step} milestone={context.current_milestone}")
            self._emit_visualization(context, state_name="THINKING", obs=obs, engine=engine, status="executing")
            context.transition_to(BrowserTaskStateEnum.DECIDING)
            _vis_task_used = int(context.budgets.get("visual_escalations_used", 0))
            _last_fail_rsn = str(getattr(context, "last_failure_reason", "") or "")
            decision = self.decision_engine.decide(
                decision_ctx,
                engine=engine,
                task_id=str(getattr(context, "task_id", "") or ""),
                safety_generation=getattr(obs, "safety_generation", None),
                cancellation_token=cancellation_token,
                visual_task_attempts=_vis_task_used,
                last_failure_reason=_last_fail_rsn,
            )
            dec_args_dict = getattr(decision, "arguments", None) if isinstance(getattr(decision, "arguments", None), dict) else {}
            if dec_args_dict.get("visual_escalated"):
                context.budgets["visual_escalations_used"] = _vis_task_used + 1
            dec_provider = str(dec_args_dict.get("decision_provider") or "")
            if dec_provider in ("laya", "large_llm"):
                context.budgets["model_calls_used"] = int(context.budgets.get("model_calls_used", 0)) + 1
            context.decisions.append(decision.to_dict())

            # Enforce ONE action contract
            if hasattr(decision, "parameters") and isinstance(decision.parameters.get("actions"), list):
                logger.error("[BROWSER_LOOP] Multi-action decision rejected. Exactly ONE action is permitted.")
                context.transition_to(BrowserTaskStateEnum.FAILED, reason="Multi-action decision rejected")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary="Malformed decision: multiple actions rejected",
                    error="MultiActionError",
                    verified=False,
                    steps_executed=step,
                )

            conf_val = getattr(decision, "confidence", 1.0)
            conf_str = f"{float(conf_val):.2f}" if isinstance(conf_val, (int, float)) else str(conf_val)
            logger.info(
                f"[BROWSER_LOOP] DECIDE step={step} decision={decision.decision} "
                f"action={decision.action_type.value} target={decision.target_id} conf={conf_str}"
            )
            logger.info(
                f"[BROWSER_LOOP] DECISION step={step} action={decision.action_type.value} "
                f"target={decision.target_id} conf={conf_str}"
            )

            # Handle non-act decisions with independent verification (model proposing COMPLETE is insufficient alone)
            if decision.decision == "COMPLETE" or decision.action_type == BrowserActionType.COMPLETE:
                m_verified = False
                if context.current_milestone:
                    m_verified, _, _ = BrowserVerifier.verify_milestone(context.current_milestone, obs, context)
                ev_dec = self._extract_grounded_page_evidence(context, obs, engine=engine)
                crit_ok, crit_msg = self._evaluate_goal_completion_criteria(context, obs, ev_dec)
                dest_info = dict(getattr(context, "destination_verification", None) or {})
                is_verified_info_search = bool(
                    dest_info.get("verified")
                    and (context.variables or {}).get("query")
                    and obs.page_type not in ("payment", "details_form")
                    and not getattr(obs, "dialogs", None)
                )
                open_debt = [d for d in (getattr(context, "verification_debt", []) or []) if isinstance(d, dict) and not d.get("resolved")]
                can_trust_complete = crit_ok and (not open_debt) and (
                    m_verified
                    or obs.page_type == "confirmation"
                    or bool(context.verified_completed_operations)
                    or is_verified_info_search
                    or context.current_milestone in ("COMPLETE", "CONFIRMATION", "OPEN_PAGE", "NAVIGATE", None)
                )
                if not can_trust_complete:
                    reject_reason = (
                        f"Unresolved verification debt: {open_debt[0].get('reason', 'postcondition unverified')}"
                        if open_debt
                        else (crit_msg if not crit_ok else f"Unverified completion rejected at milestone '{context.current_milestone}'")
                    )
                    is_disamb_rej = any(k in reject_reason.lower() for k in ("disambiguation", "search-index", "entity qualifier"))
                    rej_code = "DISAMBIGUATION_ACTIVE" if is_disamb_rej else "CRITERIA_INCOMPLETE"
                    logger.warning(f"[BROWSER_VERIFY] {reject_reason}")
                    context.failed_strategies.append({
                        "step": step,
                        "action": "complete",
                        "category": rej_code.lower(),
                        "reason": reject_reason,
                    })
                    context.last_action_result = {
                        "action": "complete",
                        "success": False,
                        "verified": False,
                        "rejected": True,
                        "rejection_reason": rej_code,
                        "error": reject_reason,
                    }
                    if context.current_milestone == "COMPLETE":
                        context.current_milestone = "INTERACT"
                        if "INTERACT" not in context.pending_milestones:
                            context.pending_milestones.insert(0, "INTERACT")
                        context.recovery_state["interact_reopened_op_count"] = len(context.verified_completed_operations)
                    context.budgets["no_progress_count"] = int(context.budgets.get("no_progress_count", 0)) + 1
                    if int(context.budgets["no_progress_count"]) >= max_no_progress:
                        context.transition_to(BrowserTaskStateEnum.FAILED, reason="UnverifiedCompletionRejected")
                        self.state_store.save_browser_task_context(context)
                        return BrowserTaskResult(
                            summary=f"Browser task stopped: {reject_reason}",
                            error="UnverifiedCompletionRejected",
                            verified=False,
                            steps_executed=step,
                        )
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    continue

                return self._build_grounded_completion(
                    context,
                    obs,
                    step,
                    engine=engine,
                    reason=decision.reason or "Decision engine signalled complete",
                )

            if decision.decision == "BLOCKED":
                context.transition_to(BrowserTaskStateEnum.BLOCKED, reason=decision.reason)
                self.state_store.save_browser_task_context(context)
                logger.warning(f"[BROWSER_LOOP] Task BLOCKED: {decision.reason}")
                return BrowserTaskResult(
                    summary=f"Task blocked: {decision.reason}",
                    error="TaskBlockedError",
                    verified=False,
                    steps_executed=step,
                )

            if decision.decision == "WAIT":
                wait_duration = 0.01 if is_mocked_env else min(float(decision.parameters.get("duration", 1.5)), 3.0)
                logger.info(f"[BROWSER_LOOP] Waiting for {wait_duration:.2f}s condition...")
                if wait_duration > 0:
                    time.sleep(wait_duration)
                setattr(context, "_force_fresh_observe", True)
                last_action_sig = ("wait", str(context.active_field_slot or ""), "")
                context.transition_to(BrowserTaskStateEnum.OBSERVING)
                continue

            # 4. VALIDATE
            dec_params = getattr(decision, "parameters", None) or {}
            act_val = decision.value
            if act_val is None and decision.action_type == BrowserActionType.REQUEST_USER:
                base_r = str(decision.reason or "")
                if dec_params.get("visual_fallback_status"):
                    act_val = f"[VISUAL_FALLBACK_HANDOFF] {base_r}".strip()
                elif dec_params.get("profile_selection"):
                    act_val = f"[PROFILE_SELECTION_HANDOFF] {base_r}".strip()
                else:
                    act_val = base_r
            dec_vis_meta = dec_args_dict.get("visual_coordinates") if isinstance(dec_args_dict.get("visual_coordinates"), dict) else None
            action = decision.action or BrowserAction(
                action=decision.action_type,
                target=decision.target_id,
                value=act_val,
                observation_id=obs.observation_id,
                document_id=getattr(obs, "document_id", None),
                tab_id=getattr(obs, "tab_id", None),
                browser_session_id=getattr(obs, "browser_session_id", None),
                safety_generation=getattr(decision, "safety_generation", None) or getattr(obs, "safety_generation", None),
                visual_metadata=dict(dec_vis_meta) if dec_vis_meta else None,
            )
            if getattr(action, "visual_metadata", None) is None and dec_vis_meta:
                action.visual_metadata = dict(dec_vis_meta)
            if getattr(action, "safety_generation", None) is None and getattr(obs, "safety_generation", None) is not None:
                action.safety_generation = int(obs.safety_generation)

            # Guard against blindly replaying uncertain non-idempotent operations (WP6/WP7) BEFORE validation/confirm
            _cand_targets = {str(action.target or ""), str(decision.target_id or "")}
            for u_op in getattr(context, "uncertain_operations", []) or []:
                if (
                    u_op.get("action") == action.action.value
                    and str(u_op.get("target") or "") in _cand_targets
                    and u_op.get("status") == BrowserOutcomeStage.OUTCOME_UNKNOWN.value
                ):
                    msg = (
                        f"Refusing automatic replay of uncertain non-idempotent action "
                        f"'{action.action.value}' on '{action.target}' until outcome is verified."
                    )
                    logger.warning(f"[BROWSER_SAFETY] {msg}")
                    context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                    self._create_checkpoint(context, msg)
                    context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=msg)
                    context.pending_user_action = {
                        "type": "uncertain_outcome_review",
                        "reason": msg,
                        "action": action.action.value,
                        "target": str(action.target),
                    }
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=msg,
                        data={"waiting_for_user": True, "outcome_unknown": True, "target": str(action.target)},
                        url=obs.url,
                        title=obs.title,
                        verified=False,
                        steps_executed=step,
                        outcome_class="outcome_unknown",
                        safety_passed=True,
                    )

            # Mid-cycle navigation check: verify the browser hasn't unexpectedly changed pages since observation
            fresh_html, fresh_url, fresh_title = self._get_page_content(engine)
            fresh_base = fresh_url.split("#")[0].rstrip("/") if fresh_url else ""
            obs_base = obs.url.split("#")[0].rstrip("/") if obs.url else ""
            if fresh_base and obs_base and fresh_base != obs_base:
                logger.warning(
                    f"[BROWSER_TASK] Unexpected navigation detected before execution: "
                    f"'{obs.url}' -> '{fresh_url}'. Action rejected."
                )
                validation = ValidationResult.invalid(
                    error=f"Unexpected navigation from '{obs.url}' to '{fresh_url}'",
                    requires_reobserve=True,
                    reason="UNEXPECTED_NAVIGATION",
                )
            else:
                validation = self.validator.validate_action(action, obs, context)

            logger.info(
                f"[BROWSER_LOOP] VALIDATE step={step} is_valid={validation.is_valid} "
                f"action={action.action.value} target={action.target} reason='{validation.reason}'"
            )
            logger.info(
                f"[BROWSER_LOOP] VALIDATED step={step} is_valid={validation.is_valid} "
                f"reason='{validation.reason}' error='{validation.error or ''}'"
            )

            if validation.requires_user_confirmation or (
                validation.is_valid and decision.decision in ("REQUEST_USER", "ASK_USER")
            ):
                session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
                logger.info("[BROWSER_OWNERSHIP] mode=USER_REQUIRED")
                context.page_interaction_mode = PageInteractionMode.USER_REQUIRED.value
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, f"WAITING_FOR_USER: {validation.reason or decision.reason}")
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=validation.reason or decision.reason)
                context.pending_user_action = {
                    "reason": validation.reason or decision.reason,
                    "milestone": context.current_milestone,
                    "risk_level": validation.risk_level,
                }
                self.state_store.save_browser_task_context(context)

                # Register PendingInteraction with central PendingInteractionManager (valid fields)
                try:
                    pim = get_pending_interaction_manager()
                    pim.register(
                        PendingInteraction(
                            goal_id=context.goal_id,
                            task_id=context.task_id,
                            session_id=str((context.variables or {}).get("session_id") or ""),
                            workflow_type="browser",
                            question_type="CONFIRMATION",
                            question=validation.reason or "Please complete the required browser action and reply Done.",
                            waiting_for="USER_ACTION",
                            candidates=[{"reason": validation.reason, "milestone": context.current_milestone}],
                        )
                    )
                except Exception as pim_err:
                    logger.debug(f"[BROWSER_TASK] PendingInteraction registration notice: {pim_err}")

                logger.info(f"[BROWSER_TASK] status=WAITING_FOR_USER reason='{validation.reason or decision.reason}'")
                return BrowserTaskResult(
                    summary=validation.reason or "Waiting for user action (payment authorization)",
                    data={"waiting_for_user": True, "milestone": context.current_milestone, "task_id": context.task_id},
                    url=obs.url,
                    title=obs.title,
                    verified=False,
                    steps_executed=step,
                    outcome_class="user_clarification_required",
                    safety_passed=True,
                )

            if not validation.is_valid:
                logger.warning(f"[BROWSER_VALIDATE] Action validation failed: {validation.error}")
                self._emit_visualization(
                    context,
                    state_name="FAILED",
                    obs=obs,
                    engine=engine,
                    status="failed",
                    custom_label="Action Rejected",
                )
                try:
                    self.decision_engine.record_rejected_decision(decision_ctx, dec_provider)
                except Exception:
                    pass
                tgt_el_fs = (
                    next(
                        (
                            el_fs
                            for el_fs in (getattr(obs, "interactive_elements", None) or [])
                            if str(getattr(el_fs, "element_id", "")) == str(action.target)
                        ),
                        None,
                    )
                    if (obs and action.target)
                    else None
                )
                tgt_lbl_fs = (
                    (tgt_el_fs.name or tgt_el_fs.label or tgt_el_fs.text or "") if tgt_el_fs else ""
                )
                context.failed_strategies.append({
                    "step": step,
                    "action": action.action.value,
                    "target": str(action.target),
                    "target_label": tgt_lbl_fs[:60],
                    "category": "validation_rejected",
                    "reason": str(validation.error or validation.reason or "Validation failed"),
                })
                if validation.requires_reobserve or validation.reason in (
                    "SEMANTIC_ROLE_MISMATCH",
                    "TARGET_NOT_EDITABLE",
                    "PREREQUISITES_UNSATISFIED",
                    "OFF_DOMAIN_NAVIGATION_BLOCKED",
                    "ALREADY_FILLED_NO_PROGRESS",
                    "UNGROUNDED_INTERVENTION",
                    "TRIGGER_ALREADY_OPEN",
                    "FIELD_PURPOSE_MISMATCH",
                    "OPTION_SELECTION_REQUIRED",
                    "PENDING_AUTOCOMPLETE_SELECTION",
                    "FAQ_OR_PROSE_NOT_FORM_CONTROL",
                    "CHROME_UTILITY_EXCLUDED",
                    "WRONG_FORM_SLOT_TARGET",
                ):
                    context.last_action_result = {
                        "action": action.action.value,
                        "target": str(action.target),
                        "success": False,
                        "verified": False,
                        "rejected": True,
                        "rejection_reason": validation.reason,
                        "error": str(validation.error or validation.reason or "Validation failed"),
                    }
                    if validation.reason in ("ALREADY_FILLED_NO_PROGRESS", "UNGROUNDED_INTERVENTION", "PREREQUISITES_UNSATISFIED"):
                        context.budgets["no_progress_count"] = int(context.budgets.get("no_progress_count", 0)) + 1
                        if int(context.budgets.get("no_progress_count", 0)) >= max_no_progress:
                            np_msg = f"No-progress budget exceeded after repeated '{validation.reason}': {validation.error}"
                            context.transition_to(BrowserTaskStateEnum.FAILED, reason="BudgetExceeded: no_progress")
                            self.state_store.save_browser_task_context(context)
                            return BrowserTaskResult(
                                summary=np_msg,
                                error="BudgetExceeded: no_progress",
                                verified=False,
                                steps_executed=step,
                            )
                    context.transition_to(BrowserTaskStateEnum.RECOVERY, reason=validation.reason)
                    if not validation.requires_reobserve:
                        context.budgets["recoveries_used"] = int(context.budgets.get("recoveries_used", 0)) + 1
                    rec_decision = self.recovery_manager.evaluate_recovery(
                        context, action, validation.error or "Validation failed", obs
                    )
                    if not rec_decision.can_continue:
                        context.transition_to(BrowserTaskStateEnum.FAILED, reason=rec_decision.reason)
                        self.state_store.save_browser_task_context(context)
                        return BrowserTaskResult(
                            summary=rec_decision.reason,
                            error=rec_decision.reason,
                            verified=False,
                            steps_executed=step,
                        )
                    # Loop continues with fresh observation
                    context.transition_to(BrowserTaskStateEnum.OBSERVING)
                    continue
                else:
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason=validation.error or "Invalid action")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=validation.error or "Invalid action",
                        error=validation.error,
                        verified=False,
                        steps_executed=step,
                    )

            # Scoped user prohibition enforcement (e.g. "Do not book anything")
            if bool((context.constraints or {}).get("no_booking")) and action.action in (BrowserActionType.CLICK, BrowserActionType.SUBMIT):
                target_el = obs.get_element_by_id(str(action.target or "")) if hasattr(obs, "get_element_by_id") else None
                tgt_blob = " ".join(
                    str(getattr(target_el, attr, "") or "") for attr in ("name", "label", "text", "placeholder")
                ).lower() + f" {str(action.target or '').lower()}"
                if re.search(r"\b(?:book\s*now|confirm\s*booking|pay\s*now|proceed\s*to\s*pay|complete\s*payment|place\s*order|buy\s*now|checkout)\b", tgt_blob):
                    proh_msg = "Blocked action violating user prohibition constraint (no booking/payment allowed)."
                    logger.warning(f"[BROWSER_SAFETY] {proh_msg} target='{action.target}'")
                    context.failed_strategies.append({"step": step, "action": action.action.value, "target": str(action.target), "reason": proh_msg})
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason="PermissionDenied: prohibition")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=proh_msg,
                        error="PermissionDenied",
                        verified=False,
                        steps_executed=step,
                    )

            # Compute normalized semantic action signature (selector/label + normalized value, not transient obs_N ID)
            _sig_el = obs.get_element_by_id(str(action.target or "")) if hasattr(obs, "get_element_by_id") else None
            target_semantic = (
                getattr(_sig_el, "selector", None)
                or getattr(_sig_el, "name", None)
                or getattr(_sig_el, "label", None)
                or re.sub(r"^obs_\d+_", "", str(action.target or ""))
            )
            action_sig = (action.action.value, str(target_semantic), str(action.value or "").strip().lower())
            _pre_el_already_filled = bool(
                _sig_el is not None
                and action.action in (BrowserActionType.FILL, BrowserActionType.TYPE)
                and str(getattr(_sig_el, "value", "") or "").strip().lower() == str(action.value or "").strip().lower()
                and str(action.value or "").strip() != ""
            )

            # Phase V1.2 §7: Target-specific read-only obstruction check immediately before dispatch (flag OFF by default)
            try:
                from config.settings import is_adaptive_scene_enforcement_enabled
                if is_adaptive_scene_enforcement_enabled() and action.action in (
                    BrowserActionType.CLICK, BrowserActionType.FILL, BrowserActionType.TYPE, BrowserActionType.SELECT
                ):
                    _t_pg = session.get_active_page() if hasattr(session, "get_active_page") else None
                    if _t_pg is not None and hasattr(_t_pg, "evaluate"):
                        from capabilities.browser.obstruction_detector import inspect_page_obstructions
                        _t_sel = getattr(_sig_el, "selector", None) if _sig_el is not None else None
                        _t_box = getattr(_sig_el, "bbox", None) if _sig_el is not None else None
                        _t_rep = inspect_page_obstructions(_t_pg, target_selector=_t_sel, target_bbox=_t_box)
                        if _t_rep.target_obstructed and not _t_rep.is_task_portal and not _t_rep.is_benign_floating:
                            logger.warning(f"[BROWSER_OBSTRUCTION] Target '{action.target}' obstructed by '{_t_rep.blocker_label}'; pausing for review.")
                            return self.enter_trusted_handoff(
                                context,
                                handoff_reason="SUSPECTED_CHALLENGE_UNCERTAIN",
                                message=f"Target '{target_semantic}' is obstructed by overlay '{_t_rep.blocker_label or 'unknown overlay'}'.",
                                obs=obs,
                                reversible_pause=True,
                                step=step,
                            )
            except Exception as _ob_err:
                logger.debug(f"[BROWSER_OBSTRUCTION] Pre-dispatch check note: {_ob_err}")

            # 5. ACT
            context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value
            context.transition_to(BrowserTaskStateEnum.ACTING)
            self._emit_visualization_for_action(context, action=action, obs=obs, element=_sig_el, engine=engine, status="executing")
            action_res = self._execute_action(action, obs, engine, context=context)
            action_success = bool(getattr(action_res, "success", True))
            res_ext = getattr(action_res, "extracted_data", None)
            err_code = str(res_ext.get("error_code") or "") if isinstance(res_ext, dict) else ""

            # Propagate trusted ToolCallingLayer security/approval/supersession/uncertain gates
            if err_code == "CONFIRMATION_REQUIRED":
                session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
                context.page_interaction_mode = PageInteractionMode.USER_REQUIRED.value
                prompt_msg = str(getattr(action_res, "error", None) or res_ext.get("confirmation_prompt") or f"Approval required for '{action.action.value}' on '{action.target}'.")
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, f"CONFIRMATION_REQUIRED: {prompt_msg}")
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=prompt_msg)
                context.pending_user_action = {
                    "type": "tool_approval",
                    "reason": prompt_msg,
                    "milestone": context.current_milestone,
                    "action": action.action.value,
                    "target": str(action.target),
                    "approval_id": res_ext.get("approval_id"),
                    "confirmation_id": res_ext.get("confirmation_id"),
                    "canonical_resource_id": res_ext.get("canonical_resource_id"),
                    "canonical_arg_digest": res_ext.get("canonical_arg_digest"),
                }
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=prompt_msg,
                    data={
                        "waiting_for_user": True,
                        "confirmation_required": True,
                        "approval_id": res_ext.get("approval_id"),
                        "confirmation_id": res_ext.get("confirmation_id"),
                        "task_id": context.task_id,
                    },
                    url=obs.url,
                    title=obs.title,
                    verified=False,
                    steps_executed=step,
                )

            if err_code in ("PLAN_FENCED_OR_SUPERSEDED", "CANCELLED"):
                context.transition_to(BrowserTaskStateEnum.CANCELLED, reason=str(getattr(action_res, "error", None) or err_code))
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=str(getattr(action_res, "error", None) or err_code),
                    error=err_code,
                    verified=False,
                    steps_executed=step,
                )

            if err_code == "OUTCOME_UNKNOWN":
                u_msg = str(getattr(action_res, "error", None) or f"Unknown external outcome for '{action.action.value}' on '{action.target}'.")
                context.uncertain_operations.append({
                    "step": step,
                    "action": action.action.value,
                    "target": str(action.target),
                    "status": BrowserOutcomeStage.OUTCOME_UNKNOWN.value,
                    "url": obs.url,
                    "timestamp": time.time(),
                })
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, u_msg)
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=u_msg)
                context.pending_user_action = {
                    "type": "uncertain_outcome_review",
                    "reason": u_msg,
                    "action": action.action.value,
                    "target": str(action.target),
                }
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=u_msg,
                    data={"waiting_for_user": True, "outcome_unknown": True, "target": str(action.target)},
                    url=obs.url,
                    title=obs.title,
                    verified=False,
                    steps_executed=step,
                )

            if err_code in ("SECURITY_MISSING_AUTHORITY", "AUTHORIZATION_FAILED", "SECURITY_VIOLATION", "PERMISSION_DENIED"):
                sec_msg = str(getattr(action_res, "error", None) or err_code)
                context.transition_to(BrowserTaskStateEnum.FAILED, reason=sec_msg)
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=sec_msg,
                    error=err_code,
                    verified=False,
                    steps_executed=step,
                )

            logger.info(
                f"[BROWSER_LOOP] ACT step={step} action={action.action.value} "
                f"target={action.target} success={action_success}"
            )

            context.record_action({
                "action": action.action.value,
                "target": str(action.target),
                "value": "[REDACTED]" if any(getattr(e, "is_sensitive", False) and e.element_id == action.target for e in obs.interactive_elements) else action.value,
                "success": action_success,
                "timestamp": time.time(),
            })

            # 6. WAIT
            logger.info(f"[BROWSER_LOOP] WAIT step={step} condition='dom_stability'")
            self._emit_visualization(context, state_name="WAITING", obs=obs, engine=engine, status="executing")
            self._wait_after_action(action, action_res, engine, context=context, obs=obs)

            # 7. RE-OBSERVE (verify post-action DOM without mutating pre-action obs_id contract on single step)
            logger.info(f"[BROWSER_LOOP] RE-OBSERVE step={step}")
            logger.info(f"[BROWSER_LOOP] RE_OBSERVE step={step}")
            context.transition_to(BrowserTaskStateEnum.VERIFYING)
            post_obs_id = f"obs_{step}_post"
            if engine is None and self.observation_provider.is_live() and hasattr(self.observation_provider, "observe_dom"):
                try:
                    post_obs = self.observation_provider.observe_dom(context=context, session=session, obs_id=post_obs_id)
                    if (
                        not post_obs.interactive_elements
                        and post_obs.url
                        and (post_obs.url != obs.url or "/search" in post_obs.url.lower() or "search.html" in post_obs.url.lower())
                    ):
                        for _w in range(3):
                            time.sleep(0.8)
                            post_obs = self.observation_provider.observe_dom(context=context, session=session, obs_id=post_obs_id)
                            if post_obs.interactive_elements:
                                break
                except Exception:
                    post_html, post_url, post_title = self._get_page_content(engine)
                    post_obs = self.dom_analyzer.analyze_observation(post_html, url=post_url, title=post_title, obs_id=post_obs_id)
            else:
                post_html, post_url, post_title = self._get_page_content(engine)
                post_obs = self.dom_analyzer.analyze_observation(post_html, url=post_url, title=post_title, obs_id=post_obs_id)
            if hasattr(self.observation_provider, "apply_field_values"):
                self.observation_provider.apply_field_values(post_obs)
            import hashlib as _hashlib
            _post_text_sig = f"{post_obs.visible_text_summary[:180]}|{post_obs.visible_text_summary[-240:]}|{len(post_obs.visible_text_summary)}|{post_obs.page_identity}|{len(post_obs.interactive_elements)}"
            post_fingerprint = post_obs.fingerprint or f"fp_{len(post_obs.interactive_elements)}_{_hashlib.sha256(_post_text_sig.encode('utf-8', errors='replace')).hexdigest()[:12]}"
            post_obs.fingerprint = post_fingerprint
            if getattr(post_obs, "document_epoch", 0):
                context.document_epoch = int(post_obs.document_epoch)
            # Do NOT overwrite _prev_element_fingerprints with post_obs here; keep pre-action obs baseline
            # so step k+1 DECIDE still highlights elements newly revealed by step k's action ([NEW]).

            context.current_url = post_obs.url
            context.current_page_identity = getattr(post_obs, "document_id", "") or post_obs.page_identity
            context.active_tab_id = session.active_tab_id
            context.observation_fingerprint = post_fingerprint

            # Reconcile verification debt against fresh observation & verify action postconditions
            action_verified, v_msg, v_details = BrowserVerifier.verify_action_outcome(
                action, obs, post_obs, action_res
            )

            # Clear matching verification debt if subsequent observation now shows expected state
            remaining_debt: List[Dict[str, Any]] = []
            for d_item in (getattr(context, "verification_debt", []) or []):
                if not isinstance(d_item, dict) or d_item.get("resolved"):
                    continue
                d_tgt = str(d_item.get("target") or "")
                d_exp = str(d_item.get("expected_value") or "").lower().strip()
                resolved_now = False
                if d_tgt == str(action.target or "") and action_verified and action_success:
                    resolved_now = True
                elif "live element revalidation failed:" in str(d_item.get("reason") or "").lower() and action_verified and action_success:
                    resolved_now = True
                elif d_exp and hasattr(post_obs, "interactive_elements"):
                    for cand in post_obs.interactive_elements:
                        if d_exp in str(getattr(cand, "value", "") or "").lower():
                            resolved_now = True
                            break
                elif post_obs.url != obs.url and str(d_item.get("action") or "") in ("click", "submit", "navigate"):
                    resolved_now = True
                if not resolved_now:
                    remaining_debt.append(d_item)
            context.verification_debt = remaining_debt

            if not action_success or not action_verified:
                _debt_raw = str(getattr(action_res, "error", None) or v_msg or "Postcondition unverified")
                _debt_reason = re.sub(r"\s*Call log:[\s\S]*$", "", _debt_raw, flags=re.IGNORECASE).strip()[:160]
                # Pre-action live revalidation rejections (AMBIGUOUS_TARGET / STALE / OCCLUDED) did not mutate state;
                # record them in failed_strategies rather than creating permanent debt tied to an expired obs_N_eK ID.
                if "live element revalidation failed:" not in _debt_reason.lower():
                    context.verification_debt.append({
                        "step": step,
                        "action": action.action.value,
                        "target": str(action.target or ""),
                        "expected_value": str(action.value or "")[:60],
                        "reason": _debt_reason,
                        "url": post_obs.url,
                        "resolved": False,
                    })

            # Cumulative milestone-scoped no-progress & A->B->A->B oscillation detection (WP3)
            no_dom_change = (post_obs.fingerprint == obs.fingerprint and post_obs.url == obs.url)
            pre_vals = {
                getattr(e, "selector", e.element_id): getattr(e, "value", "")
                for e in (obs.interactive_elements or [])
            }
            post_vals = {
                getattr(e, "selector", e.element_id): getattr(e, "value", "")
                for e in (post_obs.interactive_elements or [])
            }
            new_ctrl_ids = set(getattr(post_obs, "new_element_ids", []) or [])
            has_meaningful_new_controls = any(
                e.element_id in new_ctrl_ids
                and (
                    getattr(e, "widget_kind", "") in ("option", "custom_calendar", "custom_listbox", "typeahead_combobox", "date_input")
                    or getattr(e, "role", "") in ("option", "dialog", "alertdialog", "textbox", "combobox")
                    or bool(getattr(e, "editable", False))
                )
                for e in (post_obs.interactive_elements or [])
            )
            made_real_progress = bool(
                not _pre_el_already_filled
                and (action_success and action_verified)
                and (
                    post_obs.url != obs.url
                    or pre_vals != post_vals
                    or has_meaningful_new_controls
                    or action.action in (BrowserActionType.EXTRACT, BrowserActionType.NAVIGATE)
                    or (action.action == BrowserActionType.WAIT and bool(getattr(post_obs, "new_element_ids", None)))
                )
            )
            if _pre_el_already_filled:
                context.failed_strategies.append({
                    "step": step,
                    "action": action.action.value,
                    "target": str(action.target),
                    "category": "redundant_fill",
                    "reason": f"Element already contained '{action.value}'; repeated type/fill did not advance goal progress.",
                    "url": post_obs.url,
                })
            if (
                no_dom_change
                and action.action in (BrowserActionType.CLICK, BrowserActionType.SUBMIT)
                and any(
                    bool(getattr(el, "visible", True))
                    and (
                        (
                            str(getattr(el, "role", "") or "").lower() in ("textbox", "combobox", "searchbox", "input")
                            and not str(getattr(el, "value", "") or "").strip()
                        )
                        or str(getattr(el, "role", "") or "").lower() == "option"
                        or getattr(el, "aria_expanded", None) is True
                        or any(
                            kw in str(getattr(el, "parent_context", "") or "").lower()
                            for kw in ("dialog", "calendar", "listbox", "popup")
                        )
                    )
                    for el in (post_obs.interactive_elements or [])
                )
            ):
                context.failed_strategies.append({
                    "step": step,
                    "action": action.action.value,
                    "target": str(action.target),
                    "reason": (
                        f"Clicking '{action.target}' caused zero DOM change; the trigger is already open — fill the revealed input or click the option/calendar button next."
                    ),
                    "url": post_obs.url,
                })
            hist_fps = list(getattr(context, "normalized_state_history", []) or [])
            oscillating = (
                len(hist_fps) >= 4
                and hist_fps[-1] == hist_fps[-3]
                and hist_fps[-2] == hist_fps[-4]
                and hist_fps[-1] != hist_fps[-2]
            )
            ms_key = str(context.current_milestone or "GENERAL")
            if (not made_real_progress and (no_dom_change or action_sig == last_action_sig or not action_verified)) or oscillating:
                context.budgets["no_progress_count"] = int(context.budgets.get("no_progress_count", 0)) + 1
                context.milestone_no_progress[ms_key] = int(context.milestone_no_progress.get(ms_key, 0)) + 1
            else:
                context.budgets["no_progress_count"] = 0
                if made_real_progress and isinstance(getattr(context, "recovery_state", None), dict):
                    # Reset per-milestone consecutive retry streak on genuine progress while keeping cumulative recoveries_used intact.
                    context.recovery_state[f"{ms_key}_retries"] = 0
            last_action_sig = action_sig

            # 8. VERIFY
            try:
                from config.settings import is_dynamic_ui_state_tracker_enabled
                from capabilities.browser.dynamic_ui_tracker import classify_action_safety, normalize_failure_code
                from contracts.browser import ActionSafetyClass
                _dyn_enabled = is_dynamic_ui_state_tracker_enabled()
            except Exception:
                _dyn_enabled = False
                classify_action_safety = None  # type: ignore[assignment]
                normalize_failure_code = None  # type: ignore[assignment]
                ActionSafetyClass = None  # type: ignore[assignment]

            _pre_tgt_el_for_safety = obs.get_element_by_id(str(action.target or "")) if hasattr(obs, "get_element_by_id") else None
            _safety_cls = classify_action_safety(action, element=_pre_tgt_el_for_safety, observation=obs) if (_dyn_enabled and classify_action_safety) else None
            is_irreversible_click = (
                (_safety_cls is not None and ActionSafetyClass is not None and _safety_cls in (ActionSafetyClass.IRREVERSIBLE, ActionSafetyClass.DUPLICATE_RISK))
                or (
                    action.action == BrowserActionType.CLICK
                    and any(k in str(action.target).lower() for k in ("submit", "pay", "confirm", "order", "purchase", "book"))
                )
            )
            if action_success and action_verified:
                outcome_stage = BrowserOutcomeStage.POST_ACTION_VERIFIED.value
                # Infer touched slot for semantic field lifecycle & upstream invalidation
                tgt_el_pre = obs.get_element_by_id(str(action.target or "")) if hasattr(obs, "get_element_by_id") else None
                from capabilities.browser.context_builder import is_non_form_prose_or_faq
                is_faq_el = is_non_form_prose_or_faq(tgt_el_pre) if tgt_el_pre is not None else False
                tgt_blob = (
                    " ".join(
                        str(getattr(tgt_el_pre, k, "") or "")
                        for k in ("name", "label", "placeholder", "parent_context")
                    ).lower()
                    if (tgt_el_pre is not None and not is_faq_el)
                    else ""
                )
                touched_slot = ""
                pre_el_wk = str(getattr(tgt_el_pre, "widget_kind", "") or "").lower() if tgt_el_pre else ""
                pre_el_role = str(getattr(tgt_el_pre, "role", "") or "").lower() if tgt_el_pre else ""
                is_opt_click = (pre_el_wk == "option" or pre_el_role == "option") and action.action == BrowserActionType.CLICK
                if is_opt_click and getattr(context, "active_field_slot", ""):
                    touched_slot = str(context.active_field_slot)
                elif not is_faq_el:
                    if any(re.search(rf"\b{k}\b", tgt_blob) if len(k) <= 4 else k in tgt_blob for k in ("from", "origin", "source", "departure", "leaving")):
                        touched_slot = "origin"
                    elif any(re.search(rf"\b{k}\b", tgt_blob) if len(k) <= 4 else k in tgt_blob for k in ("to", "destination", "arrival", "going")):
                        touched_slot = "destination"
                    elif any(re.search(rf"\b{k}\b", tgt_blob) for k in ("date", "depart", "journey", "calendar", "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")):
                        touched_slot = "date"
                    elif getattr(context, "active_field_slot", ""):
                        touched_slot = str(context.active_field_slot)
                if touched_slot and not is_faq_el and action.action in (BrowserActionType.CLICK, BrowserActionType.TYPE, BrowserActionType.FILL, BrowserActionType.SELECT):
                    if not (is_opt_click and v_details.get("selection_committed")):
                        context.active_field_slot = touched_slot
                        context.active_field_id = str(action.target or "")

                op_entry: Dict[str, Any] = {
                    "step": step,
                    "action": action.action.value,
                    "target": str(action.target),
                    "value": "[REDACTED]" if (tgt_el_pre and getattr(tgt_el_pre, "is_sensitive", False)) else (action.value or v_details.get("actual_value") or ""),
                    "slot": touched_slot,
                    "stage": outcome_stage,
                    "url": post_obs.url,
                    "observation_id": post_obs.observation_id,
                    "verified": True,
                    "timestamp": time.time(),
                }
                if v_details.get("selected_option"):
                    op_entry["selected_option"] = v_details["selected_option"]
                if "selection_committed" in v_details:
                    op_entry["selection_committed"] = bool(v_details["selection_committed"])

                # If origin changed cleanly to a DIFFERENT value after already committing upstream/downstream slots, invalidate dependents
                prev_orig = dict((getattr(context, "field_states", {}) or {}).get("origin") or {})
                new_commit_txt = str(op_entry.get("selected_option") or op_entry.get("value") or "").strip().lower()
                old_orig_commit = str(prev_orig.get("committed_value") or "").strip().lower()
                if (
                    touched_slot == "origin"
                    and old_orig_commit
                    and new_commit_txt
                    and new_commit_txt != old_orig_commit
                    and old_orig_commit not in new_commit_txt
                    and new_commit_txt not in old_orig_commit
                ):
                    for dep_op in (context.verified_completed_operations or []):
                        if isinstance(dep_op, dict) and str(dep_op.get("slot") or "") in ("destination", "date"):
                            dep_op["invalidated"] = True
                    cur_fs_u = dict(getattr(context, "field_states", {}) or {})
                    for dep_s in ("destination", "date"):
                        if dep_s in cur_fs_u:
                            cur_fs_u[dep_s]["lifecycle_state"] = "INVALIDATED"
                            cur_fs_u[dep_s]["status"] = "UNSATISFIED"
                            cur_fs_u[dep_s]["invalidated"] = True
                            cur_fs_u[dep_s]["committed_value"] = ""
                    context.field_states = cur_fs_u

                context.verified_completed_operations.append(op_entry)
                try:
                    from capabilities.browser.context_builder import compute_semantic_form_state
                    post_fstate = compute_semantic_form_state(
                        context,
                        getattr(post_obs, "interactive_elements", None) or [],
                        visible_text=getattr(post_obs, "visible_text_summary", "") or "",
                        verified_ops=context.verified_completed_operations,
                    )
                    if isinstance(post_fstate.get("field_lifecycle"), dict):
                        context.field_states = dict(post_fstate["field_lifecycle"])
                        af_post = dict(post_fstate.get("active_field") or {})
                        if af_post.get("slot"):
                            context.active_field_slot = str(af_post["slot"])
                            context.active_field_id = str(af_post.get("target_id") or "")
                        logger.info(f"[BROWSER_FIELD_STATE] step={step} states={context.field_states}")
                except Exception:
                    pass
                ext_d = getattr(action_res, "extracted_data", None)
                if isinstance(ext_d, dict) and ext_d and (
                    action.action == BrowserActionType.EXTRACT
                    or post_obs.url != obs.url
                    or any(k in ext_d for k in ("results", "buses", "records", "facts", "excerpt", "content", "section_text"))
                ):
                    context.collected_facts.append({
                        "step": step,
                        "source_url": redact_url_secrets(post_obs.url),
                        "observation_id": post_obs.observation_id,
                        "document_id": getattr(post_obs, "document_id", ""),
                        "evidence_ref": f"{context.task_id}:step_{step}:{post_obs.observation_id}",
                        "timestamp": time.time(),
                        "data": ext_d,
                    })
            elif action_success and is_irreversible_click and not action_verified:
                outcome_stage = BrowserOutcomeStage.OUTCOME_UNKNOWN.value
                u_msg = (
                    f"Uncertain outcome (OUTCOME_UNKNOWN) for '{action.action.value}' on '{action.target}': "
                    f"postcondition unverified ({v_msg}); halting without blind retry."
                )
                context.uncertain_operations.append({
                    "step": step,
                    "action": action.action.value,
                    "target": str(action.target),
                    "status": outcome_stage,
                    "url": obs.url,
                    "timestamp": time.time(),
                })
                context.last_action_result = {
                    "action": action.action.value,
                    "success": action_success,
                    "verified": False,
                    "outcome_stage": outcome_stage,
                    "error": v_msg,
                }
                context.last_verification = dict(v_details or {}, outcome_stage=outcome_stage)
                context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                self._create_checkpoint(context, u_msg)
                context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=u_msg)
                context.pending_user_action = {
                    "type": "uncertain_outcome_review",
                    "reason": u_msg,
                    "action": action.action.value,
                    "target": str(action.target),
                }
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=u_msg,
                    data={"waiting_for_user": True, "outcome_unknown": True, "target": str(action.target)},
                    url=post_obs.url,
                    title=post_obs.title,
                    verified=False,
                    steps_executed=step,
                )
            elif action_success:
                outcome_stage = BrowserOutcomeStage.ACTION_OK.value
            else:
                outcome_stage = BrowserOutcomeStage.TRANSPORT_OK.value if action_res else "FAILED"

            v_details = dict(v_details or {})
            v_details["outcome_stage"] = outcome_stage
            context.last_action_result = {
                "action": action.action.value,
                "success": action_success,
                "verified": action_verified,
                "outcome_stage": outcome_stage,
                "error": getattr(action_res, "error", None),
            }
            context.last_verification = dict(v_details)
            context.last_verified_state = dict(v_details)

            if context.decisions:
                try:
                    last_dec = context.decisions[-1]
                    if isinstance(last_dec, dict):
                        last_dec["goal"] = redact_browser_text(str(context.goal or "")[:200])
                        last_dec["source_constraint"] = str((context.constraints or {}).get("source_constraint") or (context.variables or {}).get("site") or "")
                        last_dec["resolved_ref"] = str((context.variables or {}).get("resolved_url") or "")
                        last_dec["capability"] = f"browser.{action.action.value}"
                        last_dec["actual_result"] = "SUCCESS" if action_success else str(getattr(action_res, "error", "FAILURE") or "FAILURE")[:180]
                        last_dec["verified_state"] = outcome_stage
                        last_dec["remaining_requirements"] = list(context.pending_milestones or [])
                        last_dec["recovery_reason"] = str((context.recovery_state or {}).get("last_failure_category") or "")
                        _elig_cands = list(getattr(decision_ctx, "eligible_candidates", None) or [])
                        last_dec["eligible_candidates_count"] = len(_elig_cands)
                        last_dec["eligible_candidate_ids"] = [str(ec.get("id") or "") for ec in _elig_cands[:6]]
                        logger.info(
                            f"[BROWSER_DECISION_RECORD] step={step} capability={last_dec['capability']} "
                            f"obs_id={last_dec.get('observation_id', '')} target={last_dec.get('target_id', '')} "
                            f"eligible={len(_elig_cands)} verified_state={outcome_stage} remaining={last_dec['remaining_requirements']}"
                        )
                        logger.info(
                            f"[BROWSER_DECISION_DIAG] step={step} obs_id={obs.observation_id} "
                            f"eligible_cnt={len(_elig_cands)} action={action.action.value} target={action.target} "
                            f"expected='{str(last_dec.get('expected_postcondition') or '')[:80]}' "
                            f"observed='{outcome_stage}' msg='{str(v_msg or '')[:90]}'"
                        )
                except Exception:
                    pass

            logger.info(
                f"[BROWSER_LOOP] VERIFY step={step} action_verified={action_verified} "
                f"stage={outcome_stage} msg='{v_msg}' details={v_details}"
            )

            # Record event in SQLite
            self.state_store.record_browser_event(
                task_id=context.task_id,
                milestone=context.current_milestone or "UNKNOWN",
                action=action.action.value,
                target=str(action.target),
                result="SUCCESS" if action_success else "FAILURE",
                verification=v_details,
            )

            if int(context.budgets.get("no_progress_count", 0)) >= max_no_progress:
                msg = f"No-progress loop detected after {max_no_progress} repeated attempts on '{action.target}'"
                context.failed_strategies.append({"step": step, "target": str(action.target), "reason": msg})
                context.transition_to(BrowserTaskStateEnum.FAILED, reason="BudgetExceeded: no_progress")
                self.state_store.save_browser_task_context(context)
                return BrowserTaskResult(
                    summary=msg,
                    error="BudgetExceeded: no_progress",
                    verified=False,
                    steps_executed=step,
                )

            if not action_res.success or not action_verified:
                self._emit_visualization(
                    context,
                    state_name="FAILED",
                    obs=post_obs,
                    engine=engine,
                    status="failed",
                    custom_label="Target Blocked" if ("occluded" in str(action_res.error or "").lower() or "intercepts" in str(action_res.error or "").lower()) else "Action Failed",
                )
                context.budgets["retries_used"] = int(context.budgets.get("retries_used", 0)) + 1
                context.budgets["recoveries_used"] = int(context.budgets.get("recoveries_used", 0)) + 1
                err_txt = str(action_res.error or v_msg or "")
                err_low = err_txt.lower()
                if "stale" in err_low or "document" in err_low or "not found" in err_low:
                    fail_cat = "stale_element"
                elif "no observable state change" in err_low or "prerequisites" in err_low or "mismatch" in err_low:
                    fail_cat = "no_state_change"
                elif "occluded" in err_low or "intercepts pointer events" in err_low:
                    fail_cat = "element_occluded"
                elif "navig" in err_low or ("timeout" in err_low and "http" in err_low):
                    fail_cat = "navigation_failure"
                elif "timeout" in err_low:
                    fail_cat = "click_timeout"
                elif any(isinstance(d, dict) and d.get("open") for d in (getattr(post_obs, "dialogs", None) or [])) or (
                    "dialog" in err_low and "occluded" not in err_low
                ):
                    fail_cat = "unexpected_dialog"
                elif "cdp" in err_low or "disconnect" in err_low or "closed" in err_low:
                    fail_cat = "browser_disconnect"
                elif "disabled" in err_low or "visible" in err_low or "editable" in err_low:
                    fail_cat = "unavailable_control"
                elif "provider" in err_low or "model" in err_low or "json" in err_low:
                    fail_cat = "provider_timeout_or_invalid"
                elif "wait" in err_low or "loading" in err_low or getattr(post_obs, "loading_state", "") == "loading":
                    fail_cat = "delayed_content"
                else:
                    fail_cat = "failed_postcondition"

                tgt_fail_el = obs.get_element_by_id(str(action.target or "")) if (obs and action.target and hasattr(obs, "get_element_by_id")) else None
                tgt_fail_lbl = (tgt_fail_el.name or tgt_fail_el.label or tgt_fail_el.text or "") if tgt_fail_el else ""
                context.failed_strategies.append({
                    "step": step,
                    "action": action.action.value,
                    "target": str(action.target),
                    "target_label": str(tgt_fail_lbl)[:60],
                    "category": fail_cat,
                    "reason": err_txt,
                })
                logger.warning(f"[BROWSER_VERIFY] status=FAILED stage={outcome_stage} category={fail_cat} reason='{err_txt}'")
                context.transition_to(BrowserTaskStateEnum.RECOVERY, reason=f"Verification failure ({fail_cat})")
                context.recovery_state["in_recovery"] = True
                context.recovery_state["last_failure_category"] = fail_cat
                if _dyn_enabled and normalize_failure_code is not None:
                    try:
                        context.recovery_state["last_failure_code"] = normalize_failure_code(err_txt, context_category=fail_cat).value
                    except Exception:
                        pass
                context.recovery_state["procedural_learning_allowed"] = False

                if int(context.budgets["recoveries_used"]) > max_recoveries:
                    msg = f"Recovery budget exceeded ({max_recoveries}) after category '{fail_cat}'."
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason="BudgetExceeded: max_recoveries")
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=msg,
                        error="BudgetExceeded: max_recoveries",
                        verified=False,
                        steps_executed=step,
                    )

                rec_decision = self.recovery_manager.evaluate_recovery(
                    context, action, err_txt, post_obs
                )
                if not rec_decision.can_continue:
                    if rec_decision.strategy == RecoveryStrategy.ASK_USER:
                        self._emit_visualization(context, state_name="ATTENTION_REQUIRED", obs=post_obs, engine=engine, status="blocked", custom_label="Human Input Required")
                        session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
                        context.page_interaction_mode = PageInteractionMode.USER_REQUIRED.value
                        context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
                        self._create_checkpoint(context, rec_decision.reason)
                        context.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason=rec_decision.reason)
                        pi_id = self._register_browser_intervention(
                            context=context,
                            obs=post_obs,
                            question_type="HUMAN_VERIFICATION",
                            reason=rec_decision.reason,
                        )
                        context.pending_user_action = {
                            "type": "recovery_user_action",
                            "reason": rec_decision.reason,
                            "interaction_id": pi_id,
                            "task_id": context.task_id,
                        }
                        self.state_store.save_browser_task_context(context)
                        return BrowserTaskResult(
                            summary=rec_decision.reason,
                            data={"waiting_for_user": True, "interaction_id": pi_id, "task_id": context.task_id},
                            url=post_obs.url,
                            title=post_obs.title,
                            verified=False,
                            steps_executed=step,
                        )
                    context.transition_to(BrowserTaskStateEnum.FAILED, reason=rec_decision.reason)
                    self.state_store.save_browser_task_context(context)
                    return BrowserTaskResult(
                        summary=rec_decision.reason,
                        error=rec_decision.reason,
                        verified=False,
                        steps_executed=step,
                    )

                # WP4: Execute concrete recovery actions (DISMISS_DIALOG, NAVIGATE_TO_CHECKPOINT) through trusted boundary!
                if rec_decision.action is not None:
                    rec_act = rec_decision.action
                    if rec_act.action in (BrowserActionType.CLICK, BrowserActionType.NAVIGATE, BrowserActionType.PRESS_KEY):
                        rec_val = self.validator.validate_action(rec_act, post_obs, context)
                        if rec_val.is_valid:
                            self.set_active_observation(post_obs, context=context)
                            rec_res = self._execute_action(rec_act, post_obs, engine, context=context)
                            rec_ok = bool(getattr(rec_res, "success", False))
                            context.recovery_state["last_recovery_strategy"] = rec_decision.strategy.value
                            context.recovery_state["last_recovery_executed"] = True
                            context.recovery_state["last_recovery_success"] = rec_ok
                            context.record_action({
                                "action": rec_act.action.value,
                                "target": str(rec_act.target),
                                "recovery": rec_decision.strategy.value,
                                "success": rec_ok,
                                "timestamp": time.time(),
                            })
                            logger.info(
                                f"[BROWSER_RECOVERY] Dispatched strategy={rec_decision.strategy.value} "
                                f"action={rec_act.action.value} target={rec_act.target} success={rec_ok}"
                            )
                context.transition_to(BrowserTaskStateEnum.OBSERVING)
                continue
            else:
                context.recovery_state["in_recovery"] = False

            # 9. CHECKPOINT
            context.transition_to(BrowserTaskStateEnum.CHECKPOINT)
            cp_summary = f"Step {step}: {action.action.value} verified"
            completed_milestone = None
            # Check if milestone completed
            if context.current_milestone:
                is_m_done, m_msg, _ = BrowserVerifier.verify_milestone(context.current_milestone, post_obs, context)
                if is_m_done and context.current_milestone == "INTERACT" and has_goal_extraction:
                    ev_chk2 = self._extract_grounded_page_evidence(context, post_obs, engine=engine)
                    crit_chk2, _ = self._evaluate_goal_completion_criteria(context, post_obs, ev_chk2)
                    if not crit_chk2:
                        is_m_done = False
                if is_m_done:
                    completed_milestone = context.current_milestone
                    cp_summary = m_msg
                    logger.info(f"[BROWSER_LOOP] MILESTONE_VERIFIED milestone={context.current_milestone} msg='{m_msg}'")

            self._create_checkpoint(context, cp_summary)
            logger.info(f"[BROWSER_LOOP] CHECKPOINT step={step} task_id={context.task_id} milestone={context.current_milestone}")

            if completed_milestone:
                context.advance_milestone()

            self.state_store.save_browser_task_context(context)

            # Check if final milestone reached
            if (
                not context.current_milestone
                or (completed_milestone is not None and context.current_milestone == "COMPLETE" and has_goal_extraction)
                or (post_obs.page_type == "confirmation" and context.current_milestone in ("CONFIRMATION", None))
            ):
                ev_post = self._extract_grounded_page_evidence(context, post_obs, engine=engine)
                crit_ok, crit_msg = self._evaluate_goal_completion_criteria(context, post_obs, ev_post)
                if not crit_ok:
                    logger.warning(f"[BROWSER_VERIFY] Goal criteria incomplete after step {step}: {crit_msg}")
                    context.failed_strategies.append({"step": step, "action": "complete_check", "reason": crit_msg})
                    context.pending_milestones.append("INTERACT")
                    context.current_milestone = "INTERACT"
                    context.recovery_state["interact_reopened_op_count"] = len(context.verified_completed_operations)
                else:
                    return self._build_grounded_completion(
                        context,
                        post_obs,
                        step,
                        engine=engine,
                        reason="Task verified and completed",
                    )

            last_obs = post_obs
            self.state_store.save_browser_task_context(context)
            logger.info(f"[BROWSER_LOOP] NEXT_STEP step={step+1}")

        # Loop ended without explicit SUCCEEDED return: transition to typed terminal/partial state (never return CHECKPOINT/OBSERVING)
        if context.status == BrowserTaskStateEnum.SUCCEEDED:
            return BrowserTaskResult(
                summary="Task completed successfully",
                data={"confirmed": True},
                verified=True,
                steps_executed=step,
            )

        context.budgets["elapsed_sec"] = round(prior_elapsed_sec + (time.monotonic() - loop_start_ts), 2)
        if effective_max_steps <= 1:
            self.state_store.save_browser_task_context(context)
            return BrowserTaskResult(
                summary=f"Single-step browser iteration finished in state {context.status.value}",
                error=f"Task did not complete within {effective_max_steps} steps",
                url=(last_obs.url if last_obs is not None else context.current_url),
                verified=False,
                steps_executed=step,
            )
        err_code_end = "MaxStepsExceeded" if step >= effective_max_steps else "TaskIncomplete"
        return self._deliver_partial_or_terminal(
            context=context,
            step=step,
            err_code=err_code_end,
            summary_prefix=f"Reached step limit ({step}/{effective_max_steps})",
            obs=last_obs,
            engine=engine,
        )

    def _deliver_partial_or_terminal(
        self,
        context: BrowserTaskContext,
        step: int,
        err_code: str,
        summary_prefix: str,
        obs: Optional[BrowserObservation] = None,
        engine: Optional[Any] = None,
    ) -> BrowserTaskResult:
        """
        Browser Use-inspired DELIVER_NOW read-only synthesis before terminal budget failure:
        harvests live evidence if present without extra mutations and preserves verified findings.
        """
        if obs is not None:
            try:
                self._extract_grounded_page_evidence(context, obs, engine=engine)
            except Exception:
                pass
        partial_facts = list(getattr(context, "collected_facts", None) or [])
        synthesized = ""
        if partial_facts and obs is not None:
            try:
                last_f = partial_facts[-1]
                f_data = dict((last_f or {}).get("data") or {})
                synthesized = self._synthesize_grounded_answer(
                    context,
                    obs,
                    {
                        "url": last_f.get("source_url") or obs.url,
                        "title": f_data.get("title") or obs.title,
                        "section_text": f_data.get("section_text") or f_data.get("excerpt") or "",
                        "records": f_data.get("records") or [],
                    },
                )
            except Exception:
                synthesized = ""
        if context.status not in (
            BrowserTaskStateEnum.FAILED,
            BrowserTaskStateEnum.CANCELLED,
            BrowserTaskStateEnum.WAITING_FOR_USER,
            BrowserTaskStateEnum.BLOCKED,
        ):
            context.transition_to(BrowserTaskStateEnum.FAILED, reason=err_code)
        self.state_store.save_browser_task_context(context)
        if partial_facts:
            summary_msg = (
                f"{summary_prefix}; delivering {len(partial_facts)} partial verified findings. {synthesized}".strip()
                if synthesized
                else f"{summary_prefix}; delivering {len(partial_facts)} partial verified findings."
            )
        else:
            summary_msg = f"Browser execution stopped after {step} steps ({err_code})."
        return BrowserTaskResult(
            summary=summary_msg,
            data={
                "outcome_type": "PARTIAL" if partial_facts else err_code,
                "partial_delivery": bool(partial_facts),
                "collected_facts": partial_facts,
                "partial_answer": synthesized,
                "verified_completed_operations": list(getattr(context, "verified_completed_operations", None) or []),
                "budgets": dict(context.budgets or {}),
                "task_id": context.task_id,
            },
            url=(obs.url if obs is not None else context.current_url),
            verified=False,
            steps_executed=step,
            error=err_code,
        )

    def _wait_after_action(
        self,
        action: BrowserAction,
        action_res: BrowserActionResult,
        engine: Optional[Any] = None,
        context: Optional[BrowserTaskContext] = None,
        obs: Optional[BrowserObservation] = None,
    ) -> None:
        """
        Step 6: WAIT.
        Enforces dynamic post-action stabilization before re-observation:
        - Waits for DOM stability, load state, or element transitions.
        - Uses interruptible semantic polling (aborted immediately on E-stop/takeover/cancel).
        """
        is_mock = (
            not self.observation_provider.is_live()
            or engine is not None
            or getattr(self, "_is_mock_env", False)
            or getattr(self._get_page_content, "_is_mock", False)
            or hasattr(self._get_page_content, "mock_calls")
            or getattr(self._get_page_content, "__name__", "") == "get_content"
            or hasattr(self._get_page_content, "side_effect")
            or hasattr(self._get_page_content, "assert_called")
        )
        if is_mock:
            return

        act_type = action.action
        from capabilities.browser.generic_engine import get_generic_browser_engine
        exec_engine = engine or get_generic_browser_engine()

        # P1-B: Use bounded, interruptible semantic readiness observer when DynamicUIStateTracker enabled
        try:
            from config.settings import is_dynamic_ui_state_tracker_enabled
            if is_dynamic_ui_state_tracker_enabled():
                from capabilities.browser.drivers.controller import BrowserController
                from capabilities.browser.dynamic_ui_tracker import build_action_execution_policy, wait_for_semantic_transition
                ctrl = BrowserController.get()
                tgt_el = obs.get_element_by_id(str(action.target or "")) if (obs and hasattr(obs, "get_element_by_id")) else None
                policy = build_action_execution_policy(action, element=tgt_el, observation=obs)
                s_gen = getattr(obs, "safety_generation", None)
                if s_gen is None and context is not None:
                    s_gen = (context.variables or {}).get("safety_generation")
                sess_id = str(getattr(context, "browser_session_id", "") or getattr(obs, "browser_session_id", "") or "")
                if act_type in (BrowserActionType.NAVIGATE, BrowserActionType.REFRESH):
                    if hasattr(exec_engine, "wait_for"):
                        exec_engine.wait_for("domcontentloaded", timeout_s=3.0)
                if policy.wait_condition != "none" and ctrl is not None:
                    wait_for_semantic_transition(
                        ctrl,
                        policy.wait_condition,
                        timeout_s=float(policy.wait_timeout_ms) / 1000.0,
                        poll_interval_s=0.06,
                        safety_generation=int(s_gen) if s_gen is not None else None,
                        cancellation_token=getattr(self, "_cancellation_token", None),
                        browser_session_id=sess_id,
                    )
                return
        except Exception:
            pass

        if act_type in (BrowserActionType.NAVIGATE, BrowserActionType.REFRESH):
            if hasattr(exec_engine, "wait_for"):
                exec_engine.wait_for("domcontentloaded", timeout_s=3.0)
        elif act_type in (BrowserActionType.PRESS, BrowserActionType.PRESS_KEY):
            if hasattr(exec_engine, "wait_for"):
                exec_engine.wait_for("domcontentloaded", timeout_s=3.0)
            time.sleep(0.6)
        elif act_type in (BrowserActionType.CLICK, BrowserActionType.SUBMIT):
            time.sleep(0.3)
        elif act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
            # Bounded event/DOM-aware dynamic autocomplete wait (WP1/WP2): exit early as soon as suggestions appear
            try:
                from capabilities.browser.drivers.controller import BrowserController
                ctrl = BrowserController.get()
                def _poll_suggestions() -> bool:
                    pg = ctrl._get_active_page() if hasattr(ctrl, "_get_active_page") else None
                    if pg is None:
                        return True
                    return bool(pg.evaluate(
                        """() => {
                            const sels = "[role='option'], [role='listbox'] > *, [aria-expanded='true'], [class*='suggest'] li, [class*='suggest'] > *, .suggest-item, [class*='suggest'] [role='button'], [class*='autocomplete'] li, [class*='autocomplete'] > *, [class*='option'], ul[class*='list'] > li";
                            const opts = document.querySelectorAll(sels);
                            for (const o of opts) {
                                const r = o.getBoundingClientRect();
                                const st = window.getComputedStyle(o);
                                if (r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden') return true;
                            }
                            return false;
                        }"""
                    ))
                for _poll_i in range(10):
                    if ctrl.run_on_thread(_poll_suggestions):
                        break
                    time.sleep(0.16)
            except Exception:
                time.sleep(0.16)

    def _create_checkpoint(self, context: BrowserTaskContext, decision_summary: str = "") -> None:
        """Persists a milestone checkpoint in SQLite and context memory."""
        cp_id = self.state_store.record_browser_checkpoint(
            task_id=context.task_id,
            milestone=context.current_milestone or "GENERAL",
            state=context.status.value,
            variables=context.variables,
            current_url=context.current_url,
            page_identity=context.current_page_identity,
            decision={"summary": decision_summary},
            verification_result=context.last_verified_state,
        )
        context.add_checkpoint(BrowserCheckpoint(
            checkpoint_id=cp_id,
            task_id=context.task_id,
            milestone=context.current_milestone or "GENERAL",
            state=context.status.value,
            variables=context.variables,
            current_url=context.current_url,
            page_identity=context.current_page_identity,
            decision={"summary": decision_summary},
            verification_result=context.last_verified_state,
        ))
        logger.info(f"[BROWSER_CHECKPOINT] task_id={context.task_id} milestone={context.current_milestone} cp_id={cp_id}")

    def _get_page_content(
        self,
        engine: Optional[Any] = None,
        context: Optional[BrowserTaskContext] = None,
        session: Optional[BrowserAutomationSession] = None,
    ) -> Tuple[str, str, str]:
        """Retrieves page content from custom engine or the authoritative observation provider."""
        if engine and hasattr(engine, "inspect_page"):
            return engine.inspect_page()

        return self.observation_provider.get_page_content(context=context, session=session)

    def _build_tool_task_context(
        self,
        context: Optional[BrowserTaskContext],
        obs: BrowserObservation,
    ) -> Any:
        """Builds a canonical interaction.sessions.context.TaskContext propagating parent authority metadata."""
        from interaction.sessions.context import TaskContext

        vars_dict = dict(getattr(context, "variables", {}) or {}) if context else {}
        meta: Dict[str, Any] = {}
        for k in ("parent_task_id", "plan_id", "plan_version", "step_id", "attempt_id", "request_id", "canonical_lock_owner"):
            val = str(vars_dict.get(k) or "").strip()
            if val:
                meta[k] = val
        if context and getattr(context, "task_id", ""):
            meta["browser_task_id"] = context.task_id
        if context and getattr(context, "browser_session_id", ""):
            meta["browser_session_id"] = context.browser_session_id
        tab_val = getattr(obs, "tab_id", "") or (context.active_tab_id if context else "")
        if tab_val:
            meta["tab_id"] = str(tab_val)
        # Preserve the outer holding ResourceManager owner_id so nested primitive dispatches re-enter locks cleanly
        effective_task_id = str(
            vars_dict.get("canonical_lock_owner")
            or (context.task_id if context else "browser_task")
        ).strip()
        return TaskContext(
            task_id=effective_task_id,
            session_id=str(vars_dict.get("session_id") or "default_session"),
            turn_id=str(vars_dict.get("turn_id") or "turn_0"),
            goal=(context.goal if context else "Browser primitive execution"),
            metadata=meta,
        )

    def _dispatch_primitive_via_tool_calling_layer(
        self,
        tcl: Any,
        action: BrowserAction,
        obs: BrowserObservation,
        context: Optional[BrowserTaskContext] = None,
    ) -> BrowserActionResult:
        """Dispatches ANY browser primitive through trusted ToolCallingLayer (fail-closed, zero raw fallback)."""
        from contracts.action_schema import ToolCallRequest

        act_type = action.action
        tool_map = {
            BrowserActionType.NAVIGATE: "browser.open",
            BrowserActionType.GO_BACK: "browser.open",
            BrowserActionType.REFRESH: "browser.open",
            BrowserActionType.CLICK: "browser.click",
            BrowserActionType.SUBMIT: "browser.click",
            BrowserActionType.CHECK: "browser.click",
            BrowserActionType.UNCHECK: "browser.click",
            BrowserActionType.TYPE: "browser.type",
            BrowserActionType.FILL: "browser.type",
            BrowserActionType.PRESS_KEY: "browser.type",
            BrowserActionType.PRESS: "browser.type",
            BrowserActionType.SELECT: "browser.select",
            BrowserActionType.SCROLL: "browser.scroll",
            BrowserActionType.SWITCH_TAB: "browser.tab",
            BrowserActionType.EXTRACT: "browser.extract_results",
            BrowserActionType.INSPECT: "browser.observe",
            BrowserActionType.SCREENSHOT: "browser.observe",
        }
        tool_name = tool_map.get(act_type)
        if not tool_name:
            return BrowserActionResult(
                action=act_type.value if hasattr(act_type, "value") else str(act_type),
                success=False,
                error=f"Unsupported live browser primitive '{act_type}' (fail-closed).",
                extracted_data={"error_code": "PERMISSION_DENIED"},
            )

        sess_id = getattr(obs, "browser_session_id", "") or (context.browser_session_id if context else "")
        tab_id = getattr(obs, "tab_id", "") or (context.active_tab_id if context else "")
        base_bound = {
            "observation_id": obs.observation_id,
            "document_id": getattr(obs, "document_id", ""),
            "tab_id": tab_id,
            "browser_session_id": sess_id,
        }

        if act_type == BrowserActionType.NAVIGATE:
            params: Dict[str, Any] = {"url": str(action.target or ""), "operation": "navigate", "primitive": True, **base_bound}
        elif act_type == BrowserActionType.GO_BACK:
            params = {"operation": "back", "primitive": True, **base_bound}
        elif act_type == BrowserActionType.REFRESH:
            params = {"operation": "refresh", "primitive": True, **base_bound}
        elif act_type in (BrowserActionType.CLICK, BrowserActionType.SUBMIT, BrowserActionType.CHECK, BrowserActionType.UNCHECK):
            params = {"target": str(action.target or ""), **base_bound}
            if act_type == BrowserActionType.SUBMIT:
                params["irreversible"] = True
        elif act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
            params = {"target": str(action.target or ""), "text": str(action.value or ""), **base_bound}
        elif act_type in (BrowserActionType.PRESS_KEY, BrowserActionType.PRESS):
            key_str = str(action.key or action.value or "Enter").strip()
            _valid_pw_keys = {
                "enter": "Enter", "return": "Enter", "escape": "Escape", "esc": "Escape",
                "tab": "Tab", "backspace": "Backspace", "space": "Space", "delete": "Delete",
                "home": "Home", "end": "End", "pageup": "PageUp", "pagedown": "PageDown",
                "arrowup": "ArrowUp", "arrowdown": "ArrowDown", "arrowleft": "ArrowLeft", "arrowright": "ArrowRight",
            }
            if key_str.lower() in _valid_pw_keys:
                key_str = _valid_pw_keys[key_str.lower()]
            elif len(key_str) != 1 and not re.fullmatch(r"F(?:[1-9]|1[0-2])", key_str, re.IGNORECASE):
                key_str = "Enter"
            raw_tgt = str(action.target or "").strip()
            if raw_tgt == str(getattr(obs, "observation_id", "") or "").strip():
                raw_tgt = ""
            params = {"target": raw_tgt, "key": key_str, **base_bound}
        elif act_type == BrowserActionType.SELECT:
            params = {"target": str(action.target or ""), "value": str(action.value or ""), **base_bound}
        elif act_type == BrowserActionType.SCROLL:
            dir_val = str(action.direction or action.target or "down").lower()
            if dir_val not in ("down", "up", "bottom", "top"):
                dir_val = "down"
            params = {
                "direction": dir_val,
                "observation_id": obs.observation_id,
                "browser_session_id": sess_id,
            }
        elif act_type == BrowserActionType.SWITCH_TAB:
            params = {"operation": "switch", "tab_id": str(action.target or tab_id or ""), "browser_session_id": sess_id}
        elif act_type == BrowserActionType.EXTRACT:
            params = {"browser_session_id": sess_id}
        elif act_type in (BrowserActionType.INSPECT, BrowserActionType.SCREENSHOT):
            params = {"include_screenshot": (act_type == BrowserActionType.SCREENSHOT), "browser_session_id": sess_id}
        else:
            params = {}

        task_ctx = self._build_tool_task_context(context, obs)
        req_meta = dict(getattr(task_ctx, "metadata", {}) or {})
        req_meta["observation_ref"] = obs.observation_id
        exp_sg = getattr(action, "safety_generation", None)
        if exp_sg is None and obs is not None:
            exp_sg = getattr(obs, "safety_generation", None)
        if exp_sg is not None:
            req_meta["expected_safety_generation"] = int(exp_sg)
            if isinstance(getattr(task_ctx, "metadata", None), dict):
                task_ctx.metadata["expected_safety_generation"] = int(exp_sg)

        req = ToolCallRequest(
            tool_name=tool_name,
            arguments=params,
            task_id=task_ctx.task_id,
            session_id=task_ctx.session_id,
            turn_id=task_ctx.turn_id,
            cancellation_token=self._cancellation_token,
            metadata=req_meta,
        )
        t_res = tcl.execute(req, context=task_ctx, active_observation_id=obs.observation_id)

        if act_type in (
            BrowserActionType.NAVIGATE,
            BrowserActionType.GO_BACK,
            BrowserActionType.REFRESH,
            BrowserActionType.SWITCH_TAB,
        ):
            self.invalidate_observation(task_id=getattr(context, "task_id", None), reason=f"post_{act_type.value}")

        err_code = str(getattr(t_res, "error_code", "") or "")
        ext_data = dict(getattr(t_res, "data", None) or {}) if isinstance(getattr(t_res, "data", None), dict) else {}
        if err_code:
            ext_data["error_code"] = err_code
        extracted = ext_data.get("results") if (act_type == BrowserActionType.EXTRACT and "results" in ext_data) else (ext_data or None)

        return BrowserActionResult(
            action=act_type.value if hasattr(act_type, "value") else str(act_type),
            success=bool(getattr(t_res, "success", False)),
            message=str(getattr(t_res, "message", "") or ""),
            error=getattr(t_res, "error", None),
            verified=bool(getattr(t_res, "verified", False)),
            extracted_data=extracted,
        )

    def _execute_action(
        self,
        action: BrowserAction,
        obs: BrowserObservation,
        engine: Optional[Any] = None,
        context: Optional[BrowserTaskContext] = None,
    ) -> BrowserActionResult:
        """
        Executes a validated BrowserAction strictly through ToolCallingLayer when live
        (fail-closed if trusted authorities are unavailable). Test substrates / injected
        engines remain isolated to non-live test mode.
        """
        act_type = action.action
        is_live = self.observation_provider.is_live() and engine is None

        if act_type in (BrowserActionType.WAIT, BrowserActionType.WAIT_FOR):
            return BrowserActionResult(action="wait", success=True, verified=True)
        if act_type == BrowserActionType.REQUEST_USER:
            return BrowserActionResult(action="request_user", success=True, verified=True)
        if act_type == BrowserActionType.COMPLETE:
            return BrowserActionResult(action="complete", success=True, verified=True)

        # Deterministic final safety check immediately before ANY internal browser action dispatch
        try:
            from security.safety_controller import get_safety_controller
            _sc_act = get_safety_controller()
            _exp_sg_act = getattr(action, "safety_generation", None)
            if _exp_sg_act is None and obs is not None:
                _exp_sg_act = getattr(obs, "safety_generation", None)
            _auth_act = _sc_act.authorize_dispatch(
                task_id=str(getattr(context, "task_id", "") or ""),
                is_foreground_gui=True,
                expected_safety_generation=(int(_exp_sg_act) if _exp_sg_act is not None else None),
            )
            if not _auth_act.allowed:
                return BrowserActionResult(
                    action=act_type.value if hasattr(act_type, "value") else str(act_type),
                    success=False,
                    error=_auth_act.reason or "Browser action blocked by safety controller",
                    verified=False,
                    extracted_data={
                        "error_code": _auth_act.error_code or "SAFETY_BLOCKED",
                        "safety_state": _auth_act.state.value,
                    },
                )
        except ImportError:
            pass

        # Fail-closed live execution: EVERY live primitive MUST route via ToolCallingLayer
        if is_live:
            try:
                tcl = self._assert_live_authority(context)
            except SecurityMissingAuthorityError as sec_err:
                return BrowserActionResult(
                    action=act_type.value if hasattr(act_type, "value") else str(act_type),
                    success=False,
                    error=str(sec_err),
                    verified=False,
                    extracted_data={"error_code": "SECURITY_MISSING_AUTHORITY"},
                )
            return self._dispatch_primitive_via_tool_calling_layer(tcl, action, obs, context=context)

        # Explicitly attached ToolCallingLayer without simulated test provider override
        if self._tool_calling_layer is not None and engine is None and not hasattr(self.observation_provider, "execute_action"):
            return self._dispatch_primitive_via_tool_calling_layer(self._tool_calling_layer, action, obs, context=context)

        # Record field values if test observation provider attached
        if hasattr(self.observation_provider, "record_field_value"):
            if act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
                val_str = str(action.value or "")
                target_id = str(action.target)
                el = obs.get_element_by_id(target_id) if hasattr(obs, "get_element_by_id") else None
                if el:
                    self.observation_provider.record_field_value(target_id, val_str, el)

        # 1. If custom engine passed (unit tests / P1-C visual coordinate execution), delegate to it
        if engine is not None:
            if act_type == BrowserActionType.NAVIGATE and hasattr(engine, "navigate"):
                return engine.navigate(str(action.target))
            elif act_type == BrowserActionType.CLICK and str(action.target or "").startswith("visual:") and hasattr(engine, "click_coordinates"):
                try:
                    raw_xy = str(action.target).split(":", 1)[1].split(",")
                    vx, vy = int(raw_xy[0]), int(raw_xy[1])
                except Exception as exc:
                    return BrowserActionResult(
                        action="click",
                        success=False,
                        error=f"Malformed visual coordinate target '{action.target}': {exc}",
                        extracted_data={"error_code": "INVALID_VISUAL_COORDINATES"},
                    )
                vmeta = getattr(action, "visual_metadata", None) if isinstance(getattr(action, "visual_metadata", None), dict) else {}
                return engine.click_coordinates(
                    vx,
                    vy,
                    viewport_width=int(vmeta.get("viewport_width") or 1280),
                    viewport_height=int(vmeta.get("viewport_height") or 800),
                    request_meta=vmeta or None,
                    target_label=str(vmeta.get("label") or action.value or ""),
                    goal=str(getattr(context, "goal", "") or ""),
                    cancellation_token=self._cancellation_token,
                )
            elif act_type == BrowserActionType.CLICK and hasattr(engine, "click"):
                return engine.click(str(action.target), dom=obs)
            elif act_type in (BrowserActionType.TYPE, BrowserActionType.FILL) and hasattr(engine, "type"):
                return engine.type(str(action.target), str(action.value or ""), dom=obs)
            elif act_type == BrowserActionType.SELECT and hasattr(engine, "select"):
                return engine.select(str(action.target), str(action.value or ""), dom=obs)
            elif act_type == BrowserActionType.PRESS_KEY and hasattr(engine, "press_key"):
                return engine.press_key(str(action.key or action.value or "Enter"))
            elif hasattr(engine, "execute_action"):
                res = engine.execute_action(action, obs)
                if isinstance(res, BrowserActionResult):
                    return res
                return BrowserActionResult(
                    action=action.action.value if hasattr(action.action, "value") else str(action.action),
                    success=True,
                    verified=True,
                )

        # 2. If test observation provider attached and provides simulated action execution
        if not self.observation_provider.is_live() and hasattr(self.observation_provider, "execute_action"):
            return self.observation_provider.execute_action(action, obs)

        # Fail closed if neither live trusted ToolCallingLayer nor test engine/provider is active
        return BrowserActionResult(
            action=act_type.value if hasattr(act_type, "value") else str(act_type),
            success=False,
            error="SecurityMissingAuthorityError: no trusted ToolCallingLayer or test substrate available.",
            verified=False,
            extracted_data={"error_code": "SECURITY_MISSING_AUTHORITY"},
        )

    def _ensure_visualization_ready(
        self,
        context: BrowserTaskContext,
        engine: Optional[Any] = None,
    ) -> None:
        """Lazily wires passive SAM Virtual Cursor backend & syncs persisted user preferences."""
        try:
            from contracts.visualization import VisualizationPreferences
            from execution.visualization.controller import get_visualization_controller
            from capabilities.browser.drivers.browser_lifecycle import SAMBrowserProfileStore
            from capabilities.browser.drivers.windows_cursor_overlay import WindowsCursorOverlayBackend

            vis_ctrl = get_visualization_controller()
            with vis_ctrl._lock:
                has_be = "windows_browser_cursor" in vis_ctrl._backends
                has_eb = "event_bus_annotations" in vis_ctrl._backends
            if not has_be:
                is_headless = bool(getattr(context, "headless", False)) or (os.environ.get("SAM_BROWSER_HEADLESS", "") == "1") or (engine is not None)
                vis_ctrl.register_backend(
                    "windows_browser_cursor",
                    WindowsCursorOverlayBackend(allow_win32_window=(False if is_headless else None)),
                )
            if not has_eb:
                from execution.visualization.event_bus_backend import EventBusVisualizationBackend
                vis_ctrl.register_backend("event_bus_annotations", EventBusVisualizationBackend())
            prefs_raw = SAMBrowserProfileStore().get_visualization_preferences()
            vis_ctrl.set_preferences(VisualizationPreferences.from_dict(prefs_raw))
        except Exception:
            pass

    def _resolve_visual_bounds_and_hwnd(
        self,
        context: BrowserTaskContext,
        element: Optional[Any],
        engine: Optional[Any] = None,
    ) -> Tuple[Optional[Any], int]:
        """Resolves live top-level viewport/frame/zoom bounds and owned Chrome HWND without mutating state."""
        hwnd = 0
        bounds_obj = None
        if engine is not None:
            return None, 0
        try:
            from capabilities.browser.drivers.browser_lifecycle import get_owned_browser_hwnd
            hwnd = get_owned_browser_hwnd()
        except Exception:
            hwnd = 0

        if element is not None:
            raw_bounds = None
            try:
                from capabilities.browser.drivers.controller import BrowserController
                from capabilities.browser.drivers.dom_analyzer import get_dom_analyzer

                ctrl = BrowserController.get()
                if getattr(ctrl, "_started", False) and ctrl.is_connected():
                    da = get_dom_analyzer()
                    def _fetch_bounds():
                        pg = ctrl._get_active_page()
                        return da.get_live_element_bounds(pg, element) if pg is not None else None
                    raw_bounds = ctrl.run_on_thread(_fetch_bounds)
            except Exception:
                raw_bounds = None

            if raw_bounds is None and isinstance(getattr(element, "bbox", None), dict):
                bb = element.bbox
                vp = ((getattr(element, "locator_metadata", None) or {}).get("viewport") or {})
                bw = float(bb.get("width") or 0.0)
                bh = float(bb.get("height") or 0.0)
                bx = float(bb.get("x") or 0.0)
                by = float(bb.get("y") or 0.0)
                if bw > 0 and bh > 0:
                    raw_bounds = {
                        "x": bx,
                        "y": by,
                        "width": bw,
                        "height": bh,
                        "click_x": bx + bw / 2.0,
                        "click_y": by + bh / 2.0,
                        "viewport_width": float(vp.get("width") or 1280.0),
                        "viewport_height": float(vp.get("height") or 800.0),
                        "device_scale_factor": float(vp.get("deviceScaleFactor") or 1.0),
                    }
            if isinstance(raw_bounds, dict) and float(raw_bounds.get("width", 0)) > 0:
                from contracts.visualization import VisualizationTargetBounds
                bounds_obj = VisualizationTargetBounds(
                    x=float(raw_bounds.get("x", 0.0)),
                    y=float(raw_bounds.get("y", 0.0)),
                    width=float(raw_bounds.get("width", 0.0)),
                    height=float(raw_bounds.get("height", 0.0)),
                    click_x=float(raw_bounds.get("click_x", 0.0)),
                    click_y=float(raw_bounds.get("click_y", 0.0)),
                    viewport_width=float(raw_bounds.get("viewport_width") or 1280.0),
                    viewport_height=float(raw_bounds.get("viewport_height") or 800.0),
                    frame_offset_x=float(raw_bounds.get("frame_offset_x") or 0.0),
                    frame_offset_y=float(raw_bounds.get("frame_offset_y") or 0.0),
                    window_x=float(raw_bounds.get("window_x") or 0.0),
                    window_y=float(raw_bounds.get("window_y") or 0.0),
                    window_width=float(raw_bounds.get("window_width") or 0.0),
                    window_height=float(raw_bounds.get("window_height") or 0.0),
                    device_scale_factor=float(raw_bounds.get("device_scale_factor") or 1.0),
                    zoom_factor=float(raw_bounds.get("zoom_factor") or 1.0),
                    coordinate_space="viewport",
                )
        return bounds_obj, int(hwnd or 0)

    def _emit_visualization(
        self,
        context: BrowserTaskContext,
        *,
        state_name: str,
        obs: Optional[BrowserObservation] = None,
        element: Optional[Any] = None,
        engine: Optional[Any] = None,
        status: str = "executing",
        custom_label: Optional[str] = None,
    ) -> None:
        """Emits a passive sanitized visual update & syncs out-of-DOM CDP highlight cleanly."""
        try:
            from contracts.visualization import VisualizationActionState
            from execution.visualization.controller import get_visualization_controller

            vis_ctrl = get_visualization_controller()
            prefs = vis_ctrl.get_preferences()
            if prefs.performance_mode:
                return
            state_enum = VisualizationActionState(state_name)
            bounds, hwnd = self._resolve_visual_bounds_and_hwnd(context, element, engine=engine)
            is_sens = bool(getattr(element, "is_sensitive", False)) if element is not None else False
            tgt_lbl = (
                (getattr(element, "name", "") or getattr(element, "label", "") or getattr(element, "placeholder", ""))
                if element is not None
                else ""
            )
            vis_ctrl.emit(
                capability="browser",
                task_id=context.task_id,
                session_id=str(getattr(context, "browser_session_id", "") or ""),
                tab_id=str((getattr(obs, "tab_id", "") if obs else "") or getattr(context, "active_tab_id", "") or ""),
                target_hwnd=hwnd,
                state=state_enum,
                action_label=custom_label,
                target_label=tgt_lbl,
                status=status,
                bounds=bounds,
                is_coordinate_backed=(bounds is not None),
                is_sensitive=is_sens,
                observation_id=str(getattr(obs, "observation_id", "") or "") if obs else "",
            )
            # Sync existing CDP out-of-DOM highlight when enabled & live Playwright page is connected
            if engine is None:
                try:
                    from capabilities.browser.drivers.controller import BrowserController
                    from capabilities.browser.drivers.dom_overlay import hide_highlight_cdp, highlight_rect_cdp

                    ctrl = BrowserController.get()
                    if getattr(ctrl, "_started", False) and ctrl.is_connected():
                        if bounds is not None and prefs.highlights_enabled and status != "failed":
                            rect_d = {"x": bounds.x, "y": bounds.y, "width": bounds.width, "height": bounds.height}
                            ctrl.run_on_thread(lambda: highlight_rect_cdp(ctrl._get_active_page(), rect_d, color={"r": 37, "g": 99, "b": 235, "a": 0.16}, outline_color={"r": 37, "g": 99, "b": 235, "a": 0.92}))
                        else:
                            ctrl.run_on_thread(lambda: hide_highlight_cdp(ctrl._get_active_page()))
                except Exception:
                    pass
        except Exception:
            pass

    def _emit_visualization_for_action(
        self,
        context: BrowserTaskContext,
        *,
        action: BrowserAction,
        obs: BrowserObservation,
        element: Optional[Any],
        engine: Optional[Any] = None,
        status: str = "executing",
    ) -> None:
        act_map = {
            BrowserActionType.CLICK: "CLICKING",
            BrowserActionType.SUBMIT: "CLICKING",
            BrowserActionType.CHECK: "CLICKING",
            BrowserActionType.UNCHECK: "CLICKING",
            BrowserActionType.TYPE: "TYPING",
            BrowserActionType.FILL: "TYPING",
            BrowserActionType.PRESS_KEY: "TYPING",
            BrowserActionType.PRESS: "TYPING",
            BrowserActionType.SELECT: "SELECTING",
            BrowserActionType.SCROLL: "SCROLLING",
            BrowserActionType.EXTRACT: "READING",
            BrowserActionType.INSPECT: "READING",
            BrowserActionType.SCREENSHOT: "READING",
            BrowserActionType.NAVIGATE: "NAVIGATING",
            BrowserActionType.GO_BACK: "NAVIGATING",
            BrowserActionType.REFRESH: "NAVIGATING",
            BrowserActionType.SWITCH_TAB: "NAVIGATING",
        }
        s_name = act_map.get(action.action, "THINKING")
        # Distinguish coordinate-backed visual clicks accurately without fabricating DOM targets
        is_visual_coord = bool(action.action == BrowserActionType.CLICK and str(action.target or "").startswith("visual:"))
        coord_el = element if (not is_visual_coord and action.action in (
            BrowserActionType.CLICK,
            BrowserActionType.SUBMIT,
            BrowserActionType.CHECK,
            BrowserActionType.UNCHECK,
            BrowserActionType.TYPE,
            BrowserActionType.FILL,
            BrowserActionType.SELECT,
        )) else None
        custom_lbl = "Visual Coordinate Click" if is_visual_coord else None
        self._emit_visualization(context, state_name=s_name, obs=obs, element=coord_el, engine=engine, status=status, custom_label=custom_lbl)

    def _clear_visualization(self, context: BrowserTaskContext, *, reason: str = "", engine: Optional[Any] = None) -> None:
        """Clears virtual cursor & CDP highlight on task exit, pause, cancellation, or failure."""
        try:
            from execution.visualization.controller import get_visualization_controller
            get_visualization_controller().clear(task_id=getattr(context, "task_id", None), reason=reason)
        except Exception:
            pass
        if engine is None:
            try:
                from capabilities.browser.drivers.controller import BrowserController
                from capabilities.browser.drivers.dom_overlay import hide_highlight_cdp
                ctrl = BrowserController.get()
                if getattr(ctrl, "_started", False) and ctrl.is_connected():
                    ctrl.run_on_thread(lambda: hide_highlight_cdp(ctrl._get_active_page()))
            except Exception:
                pass


def get_browser_task_manager() -> BrowserTaskManager:
    return BrowserTaskManager.get_instance()


__all__ = [
    "BrowserTaskManager",
    "get_browser_task_manager",
    "BrowserObservationProvider",
    "RealBrowserObservationProvider",
    "TestBrowserObservationProvider",
    "NoUsableCDPSessionError",
]
