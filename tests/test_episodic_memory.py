import time
import json
import pytest
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

from memory.memory_manager import get_memory
from memory.episodic_memory import (
    get_episodic_memory_manager,
    cosine_similarity,
    _extract_domain,
    EpisodeState
)

@pytest.fixture(autouse=True)
def clean_db():
    """Ensures episodic tables are clean before each test."""
    db = get_memory()
    with db._db.conn() as c:
        c.execute("DELETE FROM episodic_memories")
        c.execute("DELETE FROM daily_summaries")
    yield

def test_cosine_similarity():
    assert cosine_similarity([], []) == 0.0
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert abs(cosine_similarity([1.0, 1.0], [1.0, 1.0]) - 1.0) < 1e-9
    assert abs(cosine_similarity([1.0, 0.0], [1.0, 0.0]) - 1.0) < 1e-9
    # Orthogonal
    assert cosine_similarity([1.0, 2.0], [-2.0, 1.0]) == 0.0

def test_extract_domain():
    assert _extract_domain("https://github.com/Kummithavenkatareddy/ai-assistant") == "github.com"
    assert _extract_domain("http://www.google.com/search?q=test") == "google.com"
    assert _extract_domain("youtube.com/watch") == "youtube.com"
    assert _extract_domain("None") == ""
    assert _extract_domain(None) == ""

@patch("services.proactive_suggestion_engine.ask_ai_general")
@patch("ai.gateway.generate_embeddings")
def test_create_memory_from_episode(mock_generate_embeddings, mock_ask_ai):
    episodic_mgr = get_episodic_memory_manager()
    
    # Mock LLM and Embeddings
    mock_ask_ai.return_value = json.dumps({
        "meaningful": True,
        "summary": "Implemented EpisodicMemoryManager in python",
        "people": ["Reddy"],
        "applications": ["VS Code"],
        "project": "Buddy AI Assistant",
        "websites": ["github.com"],
        "topic": "Episodic Memory",
        "importance": 8,
        "emotion": "focused",
        "follow_up": "Add unit tests"
    })
    mock_generate_embeddings.return_value = {"embedding": [0.1, 0.2, 0.3]}
    
    episode = EpisodeState()
    episode.apps_used.add("Code.exe")
    episode.urls_visited.add("github.com")
    episode.conversations.append({"role": "user", "content": "Let's build episodic memory manager."})
    episode.conversations.append({"role": "assistant", "content": "Sure, I'll write the class."})
    episode.commands_run.append({"command": "git status", "action": "run_command", "result": "success", "timestamp": "12:00:00"})
    
    episodic_mgr._create_memory_from_episode(episode, 120.0, "Coding session ended")
    
    # Verify memory is saved in DB
    db = get_memory()
    with db._db.conn() as c:
        row = c.execute("SELECT * FROM episodic_memories LIMIT 1").fetchone()
    assert row is not None
    assert row["summary"] == "Implemented EpisodicMemoryManager in python"
    assert json.loads(row["people"]) == ["Reddy"]
    assert json.loads(row["applications"]) == ["VS Code"]
    assert row["project"] == "Buddy AI Assistant"
    assert json.loads(row["websites"]) == ["github.com"]
    assert row["topic"] == "Episodic Memory"
    assert row["importance"] == 8
    assert row["emotion"] == "focused"
    assert row["follow_up"] == "Add unit tests"
    assert json.loads(row["embedding"]) == [0.1, 0.2, 0.3]

@patch("services.proactive_suggestion_engine.ask_ai_general")
@patch("ai.gateway.generate_embeddings")
def test_remember_explicitly(mock_generate_embeddings, mock_ask_ai):
    episodic_mgr = get_episodic_memory_manager()
    
    mock_ask_ai.return_value = json.dumps({
        "summary": "Reddy prefers Python over Go for AI assistants",
        "people": ["Reddy"],
        "applications": [],
        "project": "Buddy AI Assistant",
        "websites": [],
        "topic": "Preferences",
        "importance": 9,
        "emotion": "focused",
        "follow_up": ""
    })
    mock_generate_embeddings.return_value = {"embedding": [0.9, 0.8]}
    
    summary = episodic_mgr.remember_explicitly("remember this: Reddy prefers Python over Go for AI assistants", [])
    assert summary == "Reddy prefers Python over Go for AI assistants"
    
    db = get_memory()
    with db._db.conn() as c:
        row = c.execute("SELECT * FROM episodic_memories LIMIT 1").fetchone()
    assert row is not None
    assert row["summary"] == "Reddy prefers Python over Go for AI assistants"
    assert row["importance"] == 9
    assert json.loads(row["embedding"]) == [0.9, 0.8]

@patch("ai.gateway.generate_embeddings")
def test_semantic_retrieval(mock_generate_embeddings):
    episodic_mgr = get_episodic_memory_manager()
    db = get_memory()
    
    # Save a few mock memories with known embeddings
    # Memory A: related to visual models
    # Memory B: related to spotify/music
    with db._db.conn() as c:
        c.execute(
            "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("2026-07-05 12:00:00", "Worked on local vision models", "[]", "[]", "buddy", "[]", "vision", 100.0, 7, "focused", "", json.dumps([1.0, 0.0, 0.0]))
        )
        c.execute(
            "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("2026-07-05 12:05:00", "Listened to Spotify while debugging", "[]", "[]", "buddy", "[]", "music", 50.0, 3, "happy", "", json.dumps([0.0, 1.0, 0.0]))
        )
        
    # Search query: "vision models". Mock embeddings to return [0.9, 0.1, 0.0]
    mock_generate_embeddings.return_value = {"embedding": [0.9, 0.1, 0.0]}
    
    # With threshold 0.7: only visual models should match
    results = episodic_mgr.retrieve_relevant_memories("vision models", threshold=0.7)
    assert len(results) == 1
    assert results[0]["summary"] == "Worked on local vision models"
    
    # With threshold 0.0: both should match, and visual models should be first
    results_all = episodic_mgr.retrieve_relevant_memories("vision models", threshold=0.0)
    assert len(results_all) == 2
    assert results_all[0]["summary"] == "Worked on local vision models"
    assert results_all[1]["summary"] == "Listened to Spotify while debugging"

@patch("services.proactive_suggestion_engine.ask_ai_general")
def test_daily_summary_and_yesterday_retrieval(mock_ask_ai):
    episodic_mgr = get_episodic_memory_manager()
    db = get_memory()
    
    # Save a mock memory for yesterday
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    with db._db.conn() as c:
        c.execute(
            "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"{yesterday} 15:00:00", "Implemented memory layer", "[]", json.dumps(["VS Code"]), "buddy", "[]", "dev", 200.0, 8, "neutral", "", "[]")
        )
        
    mock_ask_ai.return_value = f"""{yesterday} Summary
• Implemented memory layer
• Used VS Code"""

    # Retrieve yesterday's summary
    summary = episodic_mgr.get_yesterday_summary()
    assert summary is not None
    assert "Implemented memory layer" in summary
    assert "Used VS Code" in summary
    
    # Check that summary is stored in daily_summaries table
    with db._db.conn() as c:
        row = c.execute("SELECT * FROM daily_summaries WHERE date = ?", (yesterday,)).fetchone()
    assert row is not None
    assert row["summary_text"] == f"{yesterday} Summary\n• Implemented memory layer\n• Used VS Code"
