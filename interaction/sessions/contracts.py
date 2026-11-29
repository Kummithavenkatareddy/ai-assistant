"""
Phase D Canonical Boundaries & Ownership Contracts.

Establishes the explicit boundary separation between:
1. RUNTIME STATE (owned by runtime managers in memory)
2. PERSISTENT STATE (owned by SQLite / filesystem)
3. MEMORY (contextual knowledge, read-only retrieval, zero routing authority)
4. TASK / WORKFLOW (execution owned strictly by Orchestrator / TaskScheduler)
"""

from enum import Enum
from typing import Dict, Any


class StateDomain(str, Enum):
    RUNTIME = "RUNTIME"
    PERSISTENT = "PERSISTENT"
    MEMORY = "MEMORY"
    TASK_WORKFLOW = "TASK_WORKFLOW"


# Canonical Authority Map
CANONICAL_OWNERS: Dict[str, Dict[str, str]] = {
    # Session & Conversational Context
    "session_lifecycle": {
        "domain": StateDomain.RUNTIME.value,
        "owner": "interaction.sessions.manager.SessionManager",
        "scope": "in_memory",
        "description": "Owns SessionContext and TurnContext lifetimes across turns.",
    },
    "conversational_dialogue": {
        "domain": StateDomain.RUNTIME.value,
        "owner": "interaction.conversation.manager.ConversationManager",
        "scope": "in_memory_with_sanitized_persistence",
        "description": "Owns active topic, current task label, user mood, dialogue history, and prompt synthesis.",
    },
    "voice_turn_state_machine": {
        "domain": StateDomain.RUNTIME.value,
        "owner": "interaction.voice.session.ConversationSession",
        "scope": "in_memory",
        "description": "Owns audio frame state transitions (IDLE, ACTIVATING, ACTIVE_LISTENING, TRANSCRIBING, etc.).",
    },
    
    # Task, Slots & Routing Authority
    "orchestration_authority": {
        "domain": StateDomain.TASK_WORKFLOW.value,
        "owner": "orchestration.orchestrator.Orchestrator",
        "scope": "central_decision_maker",
        "description": "Single decision authority for intent resolution, fast paths, confirmation gates, and workflow dispatch.",
    },
    "task_slot_ownership": {
        "domain": StateDomain.TASK_WORKFLOW.value,
        "owner": "core.task_context.OrchestrationTaskContext",
        "scope": "in_memory_resumable",
        "description": "Owns task goal, missing slots, resolved inputs, and completion criteria.",
    },
    "pending_clarification": {
        "domain": StateDomain.TASK_WORKFLOW.value,
        "owner": "interaction.pending.pending_interaction.PendingInteractionManager",
        "scope": "subordinate_view",
        "description": "Subordinate tracker for waiting follow-up inputs; delegates all ownership decisions to Orchestrator.",
    },
    "execution_scheduling": {
        "domain": StateDomain.TASK_WORKFLOW.value,
        "owner": "orchestration.scheduling.scheduler.DeterministicScheduler",
        "scope": "authoritative_scheduler",
        "description": "Owns queue scheduling, resource locks, and worker thread execution.",
    },

    # Memory Layers
    "working_memory": {
        "domain": StateDomain.MEMORY.value,
        "owner": "memory.memory_manager.MemoryManagerV2",
        "storage": "database/memory.db (working_memories)",
        "description": "Project-scoped short-term memories with frequency scoring and recency decay. Read-only retrieval.",
    },
    "episodic_memory": {
        "domain": StateDomain.MEMORY.value,
        "owner": "memory.episodic_memory.EpisodicMemoryManager",
        "storage": "database/memory.db (episodic_memories)",
        "description": "Semantic event history with cosine embeddings. Read-only retrieval with zero side effects.",
    },
    "task_context_index": {
        "domain": StateDomain.MEMORY.value,
        "owner": "core.task_context_index.TaskContextIndex",
        "storage": "database/memory.db (task_context_embeddings)",
        "description": "Local vector index for active/resumable tasks. Never acts as sole routing authority.",
    },

    # Persistent Storage
    "canonical_persistence": {
        "domain": StateDomain.PERSISTENT.value,
        "owner": "memory.memory_manager._DB",
        "storage": "database/memory.db",
        "description": "Primary persistent database for preferences, command history, shortcuts, projects, and summaries (WAL mode).",
    },
    "whatsapp_contacts_persistence": {
        "domain": StateDomain.PERSISTENT.value,
        "owner": "capabilities.whatsapp.contacts_db.ContactDB",
        "storage": "database/contacts.db",
        "description": "WhatsApp communication registry and E.164 phone verification store.",
    },
    "legacy_databases": {
        "domain": StateDomain.PERSISTENT.value,
        "owner": "legacy",
        "storage": "database/buddy.db",
        "description": "Legacy 0-byte database, unreferenced by runtime or tests. Preserved safely.",
    },
}


def get_canonical_owner(subsystem: str) -> Dict[str, str]:
    """Returns canonical owner metadata for a subsystem."""
    return CANONICAL_OWNERS.get(subsystem, {})
