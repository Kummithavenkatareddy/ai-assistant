"""
Architecture Integrity Tests for Sam Memory Subsystem (R3 & R3.1).

Enforces:
- Orchestrator cannot directly import Chroma or query memory SQLite tables directly.
- ExecutiveAgent cannot directly access persistent memory storage or vector DB.
- TaskContextIndex remains separate from SemanticMemoryIndex and does not use Chroma.
- Only memory/retrieval layer owns Chroma access.
- Feature workflows (Spotify, WhatsApp, Browser) do not directly access Chroma.
- Providers do not import upward into Orchestrator or UI.
- Memory service does not depend on UI.
"""

import inspect
import sys
import pytest
import orchestration.orchestrator
import agents.execution_agent
import core.task_context_index
import memory.service.memory_service
import memory.retrieval.vector_store
import memory.storage.sqlite_store
import capabilities.browser.workflow
import capabilities.spotify.workflow
import capabilities.whatsapp.workflow


def test_orchestrator_does_not_import_vector_store_or_sqlite_tables_directly():
    src = inspect.getsource(orchestration.orchestrator)
    assert "import chromadb" not in src
    assert "from chromadb" not in src
    assert "persistent_memories" not in src
    assert "persistent_memory_vectors" not in src


def test_execution_agent_does_not_manage_memory_storage_directly():
    src = inspect.getsource(agents.execution_agent)
    assert "import chromadb" not in src
    assert "from chromadb" not in src
    assert "persistent_memories" not in src
    assert "AuthoritativeMemoryStore" not in src


def test_task_context_index_does_not_use_chromadb():
    src = inspect.getsource(core.task_context_index)
    assert "import chromadb" not in src
    assert "from chromadb" not in src
    assert "persistent_memories" not in src


def test_workflows_do_not_import_chromadb_directly():
    for wf in [capabilities.browser.workflow, capabilities.spotify.workflow, capabilities.whatsapp.workflow]:
        src = inspect.getsource(wf)
        assert "import chromadb" not in src
        assert "from chromadb" not in src


def test_memory_subsystem_does_not_depend_on_ui():
    src = inspect.getsource(memory.service.memory_service)
    assert "import ui" not in src
    assert "from ui" not in src


def test_embedding_provider_does_not_depend_on_orchestration():
    import memory.embeddings.embedding_provider as emb_mod
    src = inspect.getsource(emb_mod)
    assert "import orchestration.orchestrator" not in src
    assert "from orchestration.orchestrator" not in src
    assert "import core.task_scheduler" not in src
    assert "from core.task_scheduler" not in src
    assert "from core" not in src
