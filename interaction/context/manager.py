"""
Authoritative Context Manager for Sam / Buddy.
core/context/manager.py

Orchestrates the Context Engineering workflow:
SELECT -> STRUCTURE -> ASSEMBLE -> CONSTRAIN -> DELIVER

Constructs canonical ContextPackage representations from runtime session state
and interaction decisions without owning session state or invoking model execution.
"""

from __future__ import annotations

import time
import threading
from datetime import datetime
from typing import Optional, Dict, Any, List

from logs.logger import logger
from events.state import emit_event
from contracts.decision_routing import InteractionType, InteractionDecision
from interaction.sessions.context import SessionContext, TurnContext
from interaction.context.types import (
    ContextPackage,
    UserInputComponent,
    FactItem,
    ToolDefinition,
    MemoryItem,
    ShortTermContextComponent,
    OutputFormatComponent,
    MemoryProvider,
    RetrievalProvider,
)
from interaction.context.policies import ContextPolicy, PolicyConfig


DEFAULT_ASSISTANT_INSTRUCTIONS = (
    "You are SAM, a fast, capable, and concise personal AI desktop assistant for Windows. "
    "Respond directly, accurately, and naturally. Speak concisely unless depth is explicitly requested. "
    "Your name is SAM. Never refer to yourself as Buddy. "
    "The user's preferred name is Venkata Reddy. Address the user as Venkata Reddy when appropriate.\n\n"
    "Live Data & Honesty Constraints:\n"
    "- Current system time and date are available in your context if provided.\n"
    "- For real-time external information queries (such as live currency exchange rates, stock or share prices, live financial markets): "
    "you do NOT have an active live external financial data provider configured. You MUST honestly state that live lookup for currency rates "
    "or stock prices is currently unavailable, rather than inventing values, quoting unverified historical estimates, or claiming to have checked them."
)


class DefaultMemoryProvider:
    """Canonical memory provider bridging ContextManager with SQLite memory database."""

    def get_relevant_memories(self, query: str, limit: int = 5) -> List[MemoryItem]:
        memories: List[MemoryItem] = []
        try:
            seen_keys = set()
            suppressed_keys = set()
            # 1. Authoritative ACTIVE persistent memories (excludes DELETED / SUPERSEDED)
            try:
                from memory.models import MemoryStatus  # noqa: PLC0415
                from memory.service.memory_service import get_memory_service  # noqa: PLC0415
                svc = get_memory_service()
                with svc.store._conn() as sconn:
                    srows = sconn.execute(
                        "SELECT DISTINCT key FROM persistent_memories WHERE key != '' AND status IN ('DELETED', 'SUPERSEDED')"
                    ).fetchall()
                    suppressed_keys = {str(r["key"]) for r in srows if r["key"]}
                for item in svc.list_active(limit=max(20, limit * 2)):
                    rb = svc.get(item.memory_id)
                    if rb is None or rb.status != MemoryStatus.ACTIVE:
                        continue
                    k = rb.key or rb.memory_id
                    v = rb.value or rb.content
                    if k and v and k not in seen_keys:
                        seen_keys.add(k)
                        memories.append(
                            MemoryItem(
                                memory_id=rb.memory_id,
                                key=k,
                                value=v,
                                category=rb.memory_type.value.lower(),
                                relevance_score=1.0,
                            )
                        )
            except Exception as svc_exc:
                logger.debug(f"[DefaultMemoryProvider] Authoritative MemoryService note: {svc_exc}")

            # 2. Legacy preferences / contacts fallback (skip keys deleted or superseded in SQLite)
            from memory.memory_manager import get_memory
            mem_mgr = get_memory()
            if not suppressed_keys:
                try:
                    with mem_mgr._db.conn() as conn:
                        rows = conn.execute(
                            "SELECT DISTINCT key FROM persistent_memories WHERE key != '' AND status IN ('DELETED', 'SUPERSEDED')"
                        ).fetchall()
                        suppressed_keys = {str(r["key"]) for r in rows if r["key"]}
                except Exception:
                    pass
            prefs = mem_mgr.preferences.all()
            if isinstance(prefs, dict):
                pref_entries = [{"key": dk, "value": dv} for dk, dv in prefs.items()]
            else:
                pref_entries = [p for p in (prefs or []) if isinstance(p, dict)]
            for p in pref_entries:
                k = p.get("key", "")
                v = p.get("value", "")
                if k and v and k not in seen_keys and k not in suppressed_keys and f"preference.{k}" not in suppressed_keys:
                    seen_keys.add(k)
                    memories.append(
                        MemoryItem(
                            memory_id=f"pref_{k}",
                            key=k,
                            value=v,
                            category="preference",
                            relevance_score=0.95,
                        )
                    )
            if query:
                q_lower = query.lower()
                contacts = mem_mgr.contacts.all()
                for c in contacts:
                    c_name = c.get("name", "")
                    if c_name and c_name.lower() in q_lower:
                        rel = c.get("relation", "")
                        notes = c.get("notes", "")
                        desc = f"{rel} ({notes})" if (rel and notes) else (rel or notes or "known contact")
                        memories.append(
                            MemoryItem(
                                memory_id=f"contact_{c_name}",
                                key=f"Contact: {c_name}",
                                value=desc,
                                category="contact",
                                relevance_score=0.9,
                            )
                        )
        except Exception as exc:
            logger.debug(f"[DefaultMemoryProvider] Error reading memories: {exc}")
        return memories[:limit]


_UNSET_MEMORY_PROVIDER = object()


class ContextManager:
    """
    Authoritative factory for constructing selective, bounded ContextPackages.
    Consumes canonical session state, applies context policies, and delivers
    structured context packages for downstream reasoning.
    """

    def __init__(
        self,
        default_policy: Optional[ContextPolicy] = None,
        default_memory_provider: Optional[MemoryProvider] = None,
    ) -> None:
        self._policy = default_policy or ContextPolicy()
        self._memory_provider = default_memory_provider or DefaultMemoryProvider()
        self._lock = threading.RLock()
        self._assembly_count: int = 0

    @property
    def assembly_count(self) -> int:
        with self._lock:
            return self._assembly_count

    def reset_assembly_count(self) -> None:
        with self._lock:
            self._assembly_count = 0

    def build(
        self,
        session_context: Optional[SessionContext] = None,
        turn_context: Optional[TurnContext] = None,
        interaction_decision: Optional[InteractionDecision] = None,
        custom_policy: Optional[ContextPolicy] = None,
        memory_provider: Any = _UNSET_MEMORY_PROVIDER,
        retrieval_provider: Optional[RetrievalProvider] = None,
        available_tools: Optional[List[ToolDefinition]] = None,
        instructions: Optional[str] = None,
        output_format: Optional[OutputFormatComponent] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ContextPackage:
        """
        Assembles a canonical ContextPackage for a single reasoning operation.
        Guarantees isolation of session state, bounded size, and selective component exposure.
        """
        with self._lock:
            self._assembly_count += 1

        # ------------------------------------------------------------------
        # 1. Resolve Identities
        # ------------------------------------------------------------------
        sess_id = (
            (interaction_decision.session_id if interaction_decision else None)
            or (session_context.session_id if session_context else None)
            or (turn_context.session_id if turn_context else None)
            or "default_session"
        )
        meta_turn = (metadata.get("turn_id") if isinstance(metadata, dict) else None)
        dec_turn = interaction_decision.turn_id if interaction_decision else None
        if dec_turn and dec_turn == "default_turn":
            dec_turn = None
        tc_turn = turn_context.turn_id if turn_context else None
        if tc_turn and tc_turn == "default_turn":
            tc_turn = None
        t_id = dec_turn or tc_turn or (meta_turn if meta_turn and meta_turn != "default_turn" else None) or "default_turn"
        inter_type = (
            (interaction_decision.interaction_type if interaction_decision else None)
            or (turn_context.interaction_type if turn_context and turn_context.interaction_type else None)
            or InteractionType.CHAT
        )
        if isinstance(inter_type, str):
            try:
                inter_type = InteractionType(inter_type)
            except ValueError:
                inter_type = InteractionType.CHAT

        active_tid = (
            (interaction_decision.active_task_id if interaction_decision else None)
            or (session_context.active_task_id if session_context else None)
            or (turn_context.task_id if turn_context else None)
        )

        # ------------------------------------------------------------------
        # 2. Resolve Policy & Configuration
        # ------------------------------------------------------------------
        policy = custom_policy or self._policy
        pending_int = (
            (interaction_decision.metadata.get("pending_interaction") if interaction_decision and interaction_decision.metadata else None)
            or (session_context.pending_interaction if session_context else None)
        )
        config: PolicyConfig = policy.resolve_config(
            interaction_type=inter_type,
            active_task_id=active_tid,
            pending_interaction=pending_int,
        )

        # ------------------------------------------------------------------
        # 3. Assemble User Input Component
        # ------------------------------------------------------------------
        orig_text = ""
        norm_text = ""
        if turn_context:
            orig_text = turn_context.user_transcript or turn_context.raw_user_input or ""
            norm_text = (
                (interaction_decision.normalized_text if interaction_decision and interaction_decision.normalized_text else None)
                or turn_context.normalized_transcript
                or turn_context.user_input
                or orig_text
            )
        elif interaction_decision:
            orig_text = interaction_decision.original_text
            norm_text = interaction_decision.normalized_text

        user_input_comp: Optional[UserInputComponent] = None
        if config.include_user_input and (orig_text or norm_text):
            user_input_comp = UserInputComponent(
                original_text=orig_text,
                normalized_text=norm_text or orig_text,
                turn_id=t_id,
            )

        # Fast-path for Control & Ignore: bypass expensive component assembly
        if inter_type in (InteractionType.TASK_CONTROL, InteractionType.IGNORE):
            package = ContextPackage(
                session_id=sess_id,
                turn_id=t_id,
                interaction_type=inter_type,
                context_version="1",
                active_task_id=active_tid,
                instructions=None,
                user_input=user_input_comp,
                retrieved_facts=[],
                tools=[],
                short_term_context=None,
                long_term_memory=[],
                output_format=None,
                metadata=metadata or {},
            )
            self._emit_observability(package)
            return package

        # ------------------------------------------------------------------
        # 4. Assemble Instructions (Voice-Aware Concise Style Policy)
        # ------------------------------------------------------------------
        raw_meta = dict(metadata or {})
        req_source = str(raw_meta.get("source") or (turn_context.source if turn_context else "") or "TEXT").upper().strip()
        user_lower = (norm_text or orig_text or "").lower()
        wants_depth = any(
            kw in user_lower
            for kw in ("in detail", "detailed", "step by step", "step-by-step", "deep dive", "explain thoroughly", "comprehensive", "in depth")
        )
        response_style = "text_standard"
        if req_source == "VOICE":
            response_style = "voice_detailed" if wants_depth else "voice_concise"
        raw_meta["response_style"] = response_style

        inst_comp: Optional[str] = None
        if config.include_instructions:
            base_inst = instructions or DEFAULT_ASSISTANT_INSTRUCTIONS
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            style_block = ""
            if response_style == "voice_concise" and inter_type == InteractionType.CHAT:
                style_block = (
                    "\n\n[Voice Response Policy]\n"
                    "- The user is interacting via live voice; your answer will be spoken aloud.\n"
                    "- Respond concisely in 1 to 3 natural spoken sentences (plain prose, no markdown bullets, tables, or code fences unless explicitly asked)."
                )
            elif response_style == "voice_detailed" and inter_type == InteractionType.CHAT:
                style_block = (
                    "\n\n[Voice Response Policy — Detailed Requested]\n"
                    "- Provide clear structured explanation in spoken-friendly prose without unnecessary ASCII clutter."
                )
            inst_comp = f"{base_inst}{style_block}\n\nCurrent System Time: {now_str}"

        # ------------------------------------------------------------------
        # 5. Assemble Short-Term Context
        # ------------------------------------------------------------------
        st_comp: Optional[ShortTermContextComponent] = None
        if config.include_short_term_context:
            recent_turns_data: List[Dict[str, Any]] = []
            cur_state = "IDLE"
            task_summary: Optional[str] = None
            tool_results_data: List[Dict[str, Any]] = []

            if session_context:
                cur_state = session_context.current_state
                # Bound recent turns by policy
                limit_msgs = config.max_recent_turns * 2 if config.max_recent_turns > 0 else 0
                recent_turns_data = session_context.get_history(limit=limit_msgs)
                if active_tid:
                    task_summary = f"Active task: {active_tid}"
                # Task interactions can see recent tool execution results
                if inter_type == InteractionType.TASK and session_context.recent_tool_results:
                    tool_results_data = list(session_context.recent_tool_results[-3:])

            st_comp = ShortTermContextComponent(
                recent_turns=recent_turns_data,
                active_task_summary=task_summary,
                pending_interaction=pending_int if inter_type == InteractionType.CLARIFICATION else None,
                recent_tool_results=tool_results_data,
                current_state=cur_state,
            )

        # ------------------------------------------------------------------
        # 6. Assemble Tools (Selective Exposure)
        # ------------------------------------------------------------------
        tools_list: List[ToolDefinition] = []
        if config.include_tools and available_tools:
            allowed_cats = set(config.allowed_tool_categories) if config.allowed_tool_categories else None
            for tool in available_tools:
                if allowed_cats is None or tool.category in allowed_cats or not tool.category:
                    tools_list.append(tool)
                if config.max_tools > 0 and len(tools_list) >= config.max_tools:
                    break

        # ------------------------------------------------------------------
        # 7. Assemble Retrieved Facts (Bounded + Trust Tagged)
        # ------------------------------------------------------------------
        facts_list: List[FactItem] = []
        if config.include_retrieved_facts and retrieval_provider:
            query = norm_text or orig_text
            try:
                retrieved = retrieval_provider.get_relevant_facts(query, limit=config.max_retrieved_facts)
                for item in list(retrieved[:config.max_retrieved_facts]):
                    if isinstance(item, FactItem):
                        # Ensure source-level trust is never falsely elevated
                        item_meta = dict(item.metadata or {})
                        if "trust_level" not in item_meta:
                            item_meta["trust_level"] = item.trust_level
                        item.metadata = item_meta
                        facts_list.append(item)
            except Exception as re_err:
                logger.debug(f"[ContextManager] RetrievalProvider notice: {re_err}")

        # ------------------------------------------------------------------
        # 8. Assemble Long-Term Memory (Bounded + Provenance Tagged)
        # ------------------------------------------------------------------
        memory_list: List[MemoryItem] = []
        if memory_provider is _UNSET_MEMORY_PROVIDER:
            actual_mem_provider = self._memory_provider
        else:
            actual_mem_provider = memory_provider

        if config.include_long_term_memory and actual_mem_provider:
            query = norm_text or orig_text
            try:
                memories = actual_mem_provider.get_relevant_memories(query, limit=config.max_memory_items)
                for m_item in list(memories[:config.max_memory_items]):
                    if isinstance(m_item, MemoryItem):
                        m_meta = dict(m_item.metadata or {})
                        if "trust_level" not in m_meta:
                            m_meta["trust_level"] = m_item.trust_level
                        m_item.metadata = m_meta
                        memory_list.append(m_item)
            except Exception as me:
                logger.debug(f"[ContextManager] MemoryProvider notice: {me}")

        # ------------------------------------------------------------------
        # 9. Assemble Output Format
        # ------------------------------------------------------------------
        out_comp: Optional[OutputFormatComponent] = None
        if config.include_output_format:
            if output_format:
                out_comp = output_format
            elif inter_type == InteractionType.CHAT:
                out_inst = (
                    "Provide a clear, natural, concise conversational voice response in 1-3 plain sentences."
                    if response_style == "voice_concise"
                    else "Provide a clear, direct conversational response."
                )
                out_comp = OutputFormatComponent(
                    format_type="conversational_text",
                    instructions=out_inst,
                )
            elif inter_type == InteractionType.TASK:
                out_comp = OutputFormatComponent(
                    format_type="action_plan",
                    instructions="Produce an actionable plan or tool call sequence.",
                )
            elif inter_type == InteractionType.CLARIFICATION:
                out_comp = OutputFormatComponent(
                    format_type="disambiguation_answer",
                    instructions="Resolve the pending parameter or missing input.",
                )

        # ------------------------------------------------------------------
        # 9.5 Deterministic Role-Specific Budget Enforcement (No LLM calls;
        # drops optional facts -> optional memories -> oldest turns first;
        # never truncates user_input or instructions/constraints).
        # ------------------------------------------------------------------
        trimmed_stats = self._enforce_role_budgets(
            config=config,
            instructions=inst_comp,
            user_input=user_input_comp,
            facts_list=facts_list,
            memory_list=memory_list,
            st_comp=st_comp,
        )
        raw_meta["context_budget"] = trimmed_stats

        # ------------------------------------------------------------------
        # 10. Deliver Canonical ContextPackage
        # ------------------------------------------------------------------
        package = ContextPackage(
            session_id=sess_id,
            turn_id=t_id,
            interaction_type=inter_type,
            context_version="1",
            active_task_id=active_tid,
            instructions=inst_comp,
            user_input=user_input_comp,
            retrieved_facts=facts_list,
            tools=tools_list,
            short_term_context=st_comp,
            long_term_memory=memory_list,
            output_format=out_comp,
            metadata=raw_meta,
        )

        self._emit_observability(package)
        return package

    @staticmethod
    def _enforce_role_budgets(
        *,
        config: PolicyConfig,
        instructions: Optional[str],
        user_input: Optional[UserInputComponent],
        facts_list: List[FactItem],
        memory_list: List[MemoryItem],
        st_comp: Optional[ShortTermContextComponent],
    ) -> Dict[str, Any]:
        """Trims lower-priority context layers deterministically to stay within role budgets."""
        dropped = {"facts": 0, "memories": 0, "turns": 0}

        def _chars_of_facts() -> int:
            return sum(len(f.content or "") for f in facts_list)

        def _chars_of_mem() -> int:
            return sum(len(m.key or "") + len(m.value or "") for m in memory_list)

        def _chars_of_turns() -> int:
            if not st_comp or not st_comp.recent_turns:
                return 0
            return sum(len(str(t.get("content") or t.get("text") or "")) for t in st_comp.recent_turns)

        while facts_list and _chars_of_facts() > config.max_facts_chars and config.max_facts_chars >= 0:
            facts_list.pop()
            dropped["facts"] += 1

        while memory_list and _chars_of_mem() > config.max_memory_chars and config.max_memory_chars >= 0:
            memory_list.pop()
            dropped["memories"] += 1

        if st_comp and st_comp.recent_turns:
            while len(st_comp.recent_turns) > 1 and _chars_of_turns() > config.max_history_chars:
                st_comp.recent_turns.pop(0)
                dropped["turns"] += 1

        core_chars = len(instructions or "") + (len(user_input.normalized_text or "") if user_input else 0)
        total_budget = max(core_chars, int(config.max_total_chars or 6000))

        def _total_chars() -> int:
            return core_chars + _chars_of_facts() + _chars_of_mem() + _chars_of_turns()

        # Drop lowest priority first: facts tail -> memory tail -> oldest turns (keep at least most recent user turn if present)
        while _total_chars() > total_budget:
            if facts_list:
                facts_list.pop()
                dropped["facts"] += 1
            elif memory_list:
                memory_list.pop()
                dropped["memories"] += 1
            elif st_comp and st_comp.recent_turns:
                st_comp.recent_turns.pop(0)
                dropped["turns"] += 1
            else:
                break

        return {
            "max_total_chars": total_budget,
            "final_total_chars": _total_chars(),
            "allow_llm_summarization": False,
            "dropped": dropped,
        }

    def _emit_observability(self, package: ContextPackage) -> None:
        """Dispatches structured event for debugging and telemetry."""
        payload = {
            "session_id": package.session_id,
            "turn_id": package.turn_id,
            "interaction_type": package.interaction_type.value,
            "context_version": package.context_version,
            "has_instructions": package.instructions is not None,
            "has_user_input": package.user_input is not None,
            "short_term_turns_count": len(package.short_term_context.recent_turns) if package.short_term_context else 0,
            "retrieved_facts_count": len(package.retrieved_facts),
            "tools_count": len(package.tools),
            "memory_items_count": len(package.long_term_memory),
            "output_format": package.output_format.format_type if package.output_format else None,
        }
        logger.info(
            f"[CONTEXT_ENGINE] Assembled ContextPackage for {package.interaction_type.value} "
            f"(session_id={package.session_id}, turn_id={package.turn_id}, "
            f"tools={len(package.tools)}, memory={len(package.long_term_memory)}, "
            f"facts={len(package.retrieved_facts)})"
        )
        try:
            emit_event("CONTEXT_ASSEMBLED", payload)
        except Exception as e:
            logger.debug(f"[ContextManager] emit_event notice: {e}")

        try:
            from events.bus import get_event_bus
            get_event_bus().publish("CONTEXT_ASSEMBLED", payload)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Singleton Accessors
# ---------------------------------------------------------------------------

_global_context_manager: Optional[ContextManager] = None
_cm_lock = threading.Lock()


def get_context_manager() -> ContextManager:
    """Returns thread-safe singleton ContextManager instance."""
    global _global_context_manager
    if _global_context_manager is None:
        with _cm_lock:
            if _global_context_manager is None:
                _global_context_manager = ContextManager()
    return _global_context_manager


def reset_context_manager() -> None:
    """Resets singleton ContextManager instance (primarily for testing)."""
    global _global_context_manager
    with _cm_lock:
        _global_context_manager = None


def set_context_manager(manager: Optional[ContextManager]) -> None:
    """Explicitly binds the process-wide ContextManager singleton (used by bootstrap)."""
    global _global_context_manager
    with _cm_lock:
        _global_context_manager = manager


def format_conversation_context_for_prompt() -> str:
    """Formats recent interaction history and cached screen context for prompt injection."""
    try:
        from memory.memory_manager import get_memory
        history = get_memory().history.recent(5)

        lines: List[str] = []
        try:
            from core.vision_manager import get_vision_manager
            vision_ctx = get_vision_manager().get_cached_context()
            if vision_ctx:
                lines.append(
                    f"Current Screen Context (analyzed at {vision_ctx['timestamp']}):\n"
                    f"- Summary: {vision_ctx['summary']}\n"
                    f"- Visible Elements: {len(vision_ctx['elements'])} detected\n"
                    f"- OCR Text Excerpt: {vision_ctx['ocr_text'][:100]}\n"
                )
        except Exception as ve:
            logger.warning(f"Failed to fetch vision context: {ve}")

        if history:
            for entry in reversed(history):
                cmd = entry.get("command", "")
                act = entry.get("action", "")
                params = entry.get("params", "{}")
                res = entry.get("result", "success")
                lines.append(f"User: {cmd}\nAssistant Action: {act} (params: {params}, status: {res})")

        if not lines:
            return ""
        return "Recent interaction history and context:\n" + "\n".join(lines) + "\n\n"
    except Exception as e:
        logger.warning(f"Failed to fetch conversation context: {e}")
        return ""


def format_working_memory_context_for_prompt(text: str) -> str:
    """Retrieves and formats relevant working memories for prompt injection."""
    try:
        from services.assistant_manager import assistant
        active_project = "global"
        if assistant and getattr(assistant, "project_tracker", None):
            active_project = assistant.project_tracker.active_project_name

        from memory.memory_manager import get_memory
        db = get_memory()
        memories = db.get_ranked_memories(query_text=text, active_project=active_project, limit=5)
        if not memories:
            return ""

        lines: List[str] = []
        for m in memories:
            proj = m.get("project_name", "global")
            content = m.get("content", "")
            lines.append(f"- [{proj}] {content}")

        return "Relevant project context and working memories:\n" + "\n".join(lines) + "\n\n"
    except Exception as e:
        logger.warning(f"Failed to fetch working memory context: {e}")
        return ""


def build_gemini_prompt_context(user_text: str) -> str:
    """Assembles optional conversation + vision screen context for Gemini prompt formatting."""
    context = ""
    try:
        from services.assistant_manager import assistant
        if assistant and getattr(assistant, "conversation_mode", False):
            context = format_working_memory_context_for_prompt(user_text) + format_conversation_context_for_prompt()
    except Exception as e:
        logger.warning(f"Error checking assistant conversation mode for Gemini: {e}")

    screen_context = ""
    try:
        from core.vision_manager import get_vision_manager
        ctx = get_vision_manager().get_cached_context()
        if ctx:
            screen_context = (
                f"Current Screen Context:\n"
                f"Summary: {ctx['summary']}\n"
                f"Last Analyzed: {ctx['timestamp']}\n\n"
            )
    except Exception:
        pass

    return f"{screen_context}{context}"


try:
    from providers.llm.gemini_client import register_gemini_context_builder as _register_gemini_ctx
    _register_gemini_ctx(build_gemini_prompt_context)
except Exception:
    pass
