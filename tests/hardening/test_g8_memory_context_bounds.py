"""
tests/hardening/test_g8_memory_context_bounds.py

G8: Memory Context Bounds Hardening.

All imports that could trigger the circular dependency chain are deferred to
function scope. The circular import exists at the package level
(memory.__init__ -> memory.layered_memory_manager -> core -> context_assembler ->
memory.layered_memory_manager) and is pre-existing architecture. Tests avoid it
by importing directly from the leaf module rather than through memory package.
"""
import sys
import time
import pytest
import importlib


def _import_layers():
    """Import memory_layers directly to avoid circular import via memory.__init__."""
    import importlib.util, pathlib, types
    # Import memory_layers directly without going through memory/__init__
    spec = importlib.util.spec_from_file_location(
        "memory.memory_layers",
        str(pathlib.Path("memory/memory_layers.py").resolve()),
    )
    mod = importlib.util.module_from_spec(spec)
    # Pre-register to avoid re-import issues
    if "memory.memory_layers" not in sys.modules:
        sys.modules["memory.memory_layers"] = mod
        spec.loader.exec_module(mod)
    return sys.modules["memory.memory_layers"]


def _get_bundle():
    """Import MemoryContextBundle through the fully-initialised module."""
    # By this point memory package is fully loaded by pytest; use it directly
    from memory.layered_memory_manager import MemoryContextBundle
    return MemoryContextBundle


def _make_episodic():
    ml = _import_layers()
    def factory(n=1, goal="Test goal", summary=None, strategy=None, lessons=None):
        return ml.EpisodicMemoryRecord(
            episode_id=f"ep_{n}",
            task_type="test_task",
            goal=goal,
            summary=summary or f"Summary {n}",
            successful_strategy=strategy or "Do X then Y",
            outcome="SUCCESS",
            lessons_learned=lessons or "Check edge cases",
            timestamp=time.time(),
        )
    return factory


def _make_semantic():
    ml = _import_layers()
    def factory(n=1, concept="TestConcept", content="Some knowledge"):
        return ml.SemanticMemoryRecord(
            record_id=f"sem_{n}",
            concept=concept,
            category="test",
            content=content,
            confidence=1.0,
            source="USER_EXPLICIT",
            timestamp=time.time(),
        )
    return factory


def _make_pref():
    ml = _import_layers()
    def factory(n=1, key="pref_key", value="pref_value"):
        return ml.UserPreferenceMemoryRecord(
            preference_id=f"pref_{n}",
            key=key,
            category="test",
            value=value,
            timestamp=time.time(),
        )
    return factory


# ============================================================================
# G8: Per-record bounds — Episodic
# ============================================================================

def test_g8_huge_episodic_bounded():
    ml = _import_layers()
    ep = _make_episodic()
    rec = ep(goal="X" * 10000, summary="X" * 10000, strategy="X" * 5000)
    assert len(rec.format_for_prompt()) <= ml.PER_RECORD_EPISODIC_CHARS


def test_g8_stored_episodic_unchanged():
    ep = _make_episodic()
    huge = "A" * 5000
    rec = ep(goal=huge, summary=huge)
    _ = rec.format_for_prompt()
    assert rec.goal == huge
    assert rec.summary == huge


def test_g8_episodic_empty_safe():
    ml = _import_layers()
    ep = _make_episodic()
    rec = ep(goal="", summary="", strategy="", lessons="")
    result = rec.format_for_prompt()
    assert isinstance(result, str)
    assert len(result) <= ml.PER_RECORD_EPISODIC_CHARS


def test_g8_episodic_metadata_preserved():
    ep = _make_episodic()
    rec = ep(goal="M" * 10000)
    assert "test_task" in rec.format_for_prompt()


def test_g8_episodic_unicode_safe():
    ml = _import_layers()
    ep = _make_episodic()
    rec = ep(goal="\u65e5\u672c\u8a9e" * 300, summary="\u0393\u03b5\u03b9\u03b1" * 200)
    assert len(rec.format_for_prompt()) <= ml.PER_RECORD_EPISODIC_CHARS


def test_g8_episodic_one_over_limit_has_suffix():
    ml = _import_layers()
    ep = _make_episodic()
    header = "- Past Episode (test_task): "
    budget = ml.PER_RECORD_EPISODIC_CHARS - len(header)
    rec = ep(goal="H" * (budget + 10), summary="", strategy="", lessons="")
    result = rec.format_for_prompt()
    assert len(result) <= ml.PER_RECORD_EPISODIC_CHARS
    assert ml._TRUNCATION_SUFFIX in result


# ============================================================================
# G8: Per-record bounds — Semantic
# ============================================================================

def test_g8_huge_semantic_bounded():
    ml = _import_layers()
    sem = _make_semantic()
    assert len(sem(content="Y" * 10000).format_for_prompt()) <= ml.PER_RECORD_SEMANTIC_CHARS


def test_g8_stored_semantic_unchanged():
    sem = _make_semantic()
    huge = "B" * 5000
    rec = sem(content=huge)
    _ = rec.format_for_prompt()
    assert rec.content == huge


def test_g8_semantic_concept_preserved():
    sem = _make_semantic()
    rec = sem(concept="ImportantConcept", content="C" * 10000)
    assert "ImportantConcept" in rec.format_for_prompt()


def test_g8_semantic_exactly_at_limit_no_suffix():
    ml = _import_layers()
    sem = _make_semantic()
    prefix = "- [TestConcept] "
    budget = ml.PER_RECORD_SEMANTIC_CHARS - len(prefix)
    rec = sem(concept="TestConcept", content="D" * budget)
    result = rec.format_for_prompt()
    assert len(result) <= ml.PER_RECORD_SEMANTIC_CHARS
    assert ml._TRUNCATION_SUFFIX not in result


def test_g8_semantic_one_over_limit_has_suffix():
    ml = _import_layers()
    sem = _make_semantic()
    prefix = "- [TestConcept] "
    budget = ml.PER_RECORD_SEMANTIC_CHARS - len(prefix)
    rec = sem(concept="TestConcept", content="E" * (budget + 50))
    result = rec.format_for_prompt()
    assert len(result) <= ml.PER_RECORD_SEMANTIC_CHARS
    assert ml._TRUNCATION_SUFFIX in result


def test_g8_semantic_unicode_safe():
    ml = _import_layers()
    sem = _make_semantic()
    rec = sem(content="\u0645\u0631\u062d\u0628\u0627" * 300)
    assert len(rec.format_for_prompt()) <= ml.PER_RECORD_SEMANTIC_CHARS


# ============================================================================
# G8: Per-record bounds — Preference
# ============================================================================

def test_g8_huge_preference_bounded():
    ml = _import_layers()
    pref = _make_pref()
    assert len(pref(value="Z" * 10000).format_for_prompt()) <= ml.PER_RECORD_PREFERENCE_CHARS


def test_g8_stored_preference_unchanged():
    pref = _make_pref()
    huge = "F" * 5000
    rec = pref(value=huge)
    _ = rec.format_for_prompt()
    assert rec.value == huge


def test_g8_preference_key_preserved():
    pref = _make_pref()
    rec = pref(key="my_important_key", value="G" * 10000)
    assert "my_important_key" in rec.format_for_prompt()


def test_g8_preference_empty_safe():
    ml = _import_layers()
    pref = _make_pref()
    rec = pref(value="")
    result = rec.format_for_prompt()
    assert isinstance(result, str)
    assert len(result) <= ml.PER_RECORD_PREFERENCE_CHARS


def test_g8_preference_unicode_safe():
    ml = _import_layers()
    pref = _make_pref()
    rec = pref(value="\u0928\u092e\u0938\u094d\u0924\u0947" * 200)
    assert len(rec.format_for_prompt()) <= ml.PER_RECORD_PREFERENCE_CHARS


# ============================================================================
# G8: Aggregate budget
# ============================================================================

def test_g8_many_records_within_aggregate():
    MemoryContextBundle = _get_bundle()
    ep, sem, pref = _make_episodic(), _make_semantic(), _make_pref()
    huge = "X" * 5000
    bundle = MemoryContextBundle(
        episodic_memories=[ep(n=i, goal=huge, summary=huge) for i in range(5)],
        semantic_memories=[sem(n=i, content=huge) for i in range(3)],
        user_preferences=[pref(n=i, value=huge) for i in range(5)],
        max_total_chars=4000,
    )
    assert len(bundle.to_prompt_context()) <= 4000


def test_g8_regression_single_colossal_record():
    MemoryContextBundle = _get_bundle()
    ep = _make_episodic()
    colossal = "X" * 100000
    bundle = MemoryContextBundle(
        episodic_memories=[ep(goal=colossal, summary=colossal, strategy=colossal)],
        max_total_chars=4000,
    )
    assert len(bundle.to_prompt_context()) <= 4000


def test_g8_aggregate_wins_over_per_record_limits():
    MemoryContextBundle = _get_bundle()
    ep = _make_episodic()
    episodic = [ep(n=i, goal="A" * 5000) for i in range(10)]
    bundle = MemoryContextBundle(episodic_memories=episodic, max_total_chars=2000)
    assert len(bundle.to_prompt_context()) <= 2000


def test_g8_relevance_ordering_preserved():
    MemoryContextBundle = _get_bundle()
    ep = _make_episodic()
    records = [ep(n=i, goal=f"goal_rank_{i}") for i in range(3)]
    bundle = MemoryContextBundle(episodic_memories=records, max_total_chars=4000)
    ctx = bundle.to_prompt_context()
    p0, p1, p2 = ctx.find("goal_rank_0"), ctx.find("goal_rank_1"), ctx.find("goal_rank_2")
    assert p0 != -1 and p1 != -1 and p2 != -1
    assert p0 < p1 < p2


def test_g8_fifty_large_records_within_budget():
    MemoryContextBundle = _get_bundle()
    ep, sem, pref = _make_episodic(), _make_semantic(), _make_pref()
    huge = "L" * 3000
    bundle = MemoryContextBundle(
        episodic_memories=[ep(n=i, goal=huge, summary=huge) for i in range(20)],
        semantic_memories=[sem(n=i, content=huge) for i in range(20)],
        user_preferences=[pref(n=i, value=huge) for i in range(15)],
        max_total_chars=4000,
    )
    assert len(bundle.to_prompt_context()) <= 4000


# ============================================================================
# G8: ContextAssembler constants intact
# ============================================================================

def test_g8_context_assembler_constants_intact():
    from interaction.context.assembler import ContextAssembler
    ca = ContextAssembler()
    assert ca.max_visible_chars == 600
    assert ca.DEFAULT_MAX_SEMANTIC_CHARS == 800
    assert ca.DEFAULT_MAX_EPISODIC_CHARS == 800


def test_g8_assembler_huge_bundle_does_not_overflow(tmp_path):
    from interaction.context.assembler import ContextAssembler
    from core.prompt_builder import PromptBuilder
    from contracts.task_state import CanonicalTaskState
    from memory.layered_memory_manager import MemoryContextBundle

    ca = ContextAssembler()
    pb = PromptBuilder()
    ep, sem = _make_episodic(), _make_semantic()
    huge = "R" * 10000
    bundle = MemoryContextBundle(
        episodic_memories=[ep(n=i, goal=huge, summary=huge) for i in range(5)],
        semantic_memories=[sem(n=i, content=huge) for i in range(3)],
        max_total_chars=4000,
    )
    task_state = CanonicalTaskState(task_id="test_g8", session_id="s1", goal="Test G8")
    ctx = ca.assemble(task_state=task_state, memory_bundle=bundle)
    prompt = pb.build_prompt(ctx)
    assert len(prompt) < 200000
