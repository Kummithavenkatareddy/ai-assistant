"""
Tests for Memory Embedding Provider Boundary (R3).
"""

import pytest
from memory.embeddings.embedding_provider import (
    DefaultEmbeddingProvider,
    normalize_vector,
    cosine_similarity,
)


def test_embedding_metadata_and_dimensions():
    provider = DefaultEmbeddingProvider(dimension=384, version="1.0.0")
    meta = provider.get_metadata()
    assert meta.dimension == 384
    assert meta.version == "1.0.0"
    assert meta.model_name == "sam-dense-v1"


def test_deterministic_local_projection():
    provider = DefaultEmbeddingProvider(dimension=384)
    text1 = "User prefers dark mode"
    text2 = "User prefers dark mode"
    text3 = "Completely different topic about cooking"

    vec1 = provider.embed_text(text1)
    vec2 = provider.embed_text(text2)
    vec3 = provider.embed_text(text3)

    assert len(vec1) == 384
    # Identical inputs must yield identical vectors
    assert vec1 == vec2

    # Different inputs must have different vectors and lower similarity
    sim_identical = cosine_similarity(vec1, vec2)
    sim_diff = cosine_similarity(vec1, vec3)
    assert pytest.approx(sim_identical, 0.001) == 1.0
    assert sim_diff < sim_identical


def test_empty_input_embedding():
    provider = DefaultEmbeddingProvider(dimension=384)
    vec = provider.embed_text("")
    assert len(vec) == 384
    assert all(x == 0.0 for x in vec)


def test_vector_normalization():
    raw = [3.0, 4.0]
    norm = normalize_vector(raw)
    assert len(norm) == 2
    assert pytest.approx(norm[0]**2 + norm[1]**2, 0.001) == 1.0
    assert pytest.approx(norm[0], 0.001) == 0.6
    assert pytest.approx(norm[1], 0.001) == 0.8
