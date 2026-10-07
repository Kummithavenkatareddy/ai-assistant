"""
Persistent Memory Subsystem for Sam (R3).
"""

from memory.models import (
    MemoryType,
    MemoryStatus,
    SensitivityLevel,
    EmbeddingMetadata,
    MemoryItem,
    MemorySearchResult,
    MemoryPolicyDecision,
)
from memory.embeddings.embedding_provider import (
    BaseEmbeddingProvider,
    DefaultEmbeddingProvider,
    get_embedding_provider,
)
from memory.storage.sqlite_store import (
    AuthoritativeMemoryStore,
    get_memory_store,
)
from memory.retrieval.vector_store import (
    MemoryVectorStore,
    get_vector_store,
)
from memory.retrieval.hybrid_retriever import (
    HybridMemoryRetriever,
    HybridRankingWeights,
    get_hybrid_retriever,
)
from memory.policy.memory_policy import (
    MemoryPolicy,
    get_memory_policy,
)
from memory.service.memory_service import (
    MemoryService,
    get_memory_service,
)
from memory.memory_layers import (
    MemoryLayerType,
    MemoryLayerSpec,
    ConversationSessionMemory,
    TaskWorkingMemory,
    EpisodicMemoryRecord,
    SemanticMemoryRecord,
    UserPreferenceMemoryRecord,
    ALL_MEMORY_LAYER_SPECS,
)
from memory.layered_memory_manager import (
    LayeredMemoryManager,
    MemoryContextBundle,
    get_layered_memory_manager,
)

__all__ = [
    "MemoryType",
    "MemoryStatus",
    "SensitivityLevel",
    "EmbeddingMetadata",
    "MemoryItem",
    "MemorySearchResult",
    "MemoryPolicyDecision",
    "BaseEmbeddingProvider",
    "DefaultEmbeddingProvider",
    "get_embedding_provider",
    "AuthoritativeMemoryStore",
    "get_memory_store",
    "MemoryVectorStore",
    "get_vector_store",
    "HybridMemoryRetriever",
    "HybridRankingWeights",
    "get_hybrid_retriever",
    "MemoryPolicy",
    "get_memory_policy",
    "MemoryService",
    "get_memory_service",
    # Layered Memory Architecture (Phase 3)
    "MemoryLayerType",
    "MemoryLayerSpec",
    "ConversationSessionMemory",
    "TaskWorkingMemory",
    "EpisodicMemoryRecord",
    "SemanticMemoryRecord",
    "UserPreferenceMemoryRecord",
    "ALL_MEMORY_LAYER_SPECS",
    "LayeredMemoryManager",
    "MemoryContextBundle",
    "get_layered_memory_manager",
]
